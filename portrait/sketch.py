"""Convert a local photograph to a one-marker sketch and trace its ink lines."""
import json
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from PIL import Image, ImageOps
from skimage.filters import apply_hysteresis_threshold, threshold_otsu
from skimage.measure import approximate_polygon
from skimage.morphology import skeletonize

from .path import image_scale


def read_image(source, max_side):
    with Image.open(source, formats=('JPEG', 'PNG', 'WEBP')) as image:
        image = ImageOps.exif_transpose(image)
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        if min(image.size) < 2:
            raise ValueError('the picture is too narrow to sketch')
        rgba = image.convert('RGBA')
        white = Image.new('RGB', rgba.size, 'white')
        white.paste(rgba, mask=rgba.getchannel('A'))
    return white


def line_centers(source):
    """Thin existing ink to one pixel so each pen mark has one path."""
    # At page scale, 512 samples resolve the pen width without tracing every ink edge irregularity.
    gray = np.asarray(read_image(source, 512).convert('L'))
    if gray.min() == gray.max():
        raise ValueError('no drawable lines found in the supplied sketch')
    strength = 255 - gray
    dark = float(threshold_otsu(strength))
    # Keep the lighter ends of strokes connected to dark ink, such as eyelids and hair strands.
    ink = apply_hysteresis_threshold(strength, dark * .4, dark)
    return Image.fromarray(np.where(skeletonize(ink), 0, 255).astype(np.uint8))


def trace_lines(sketch):
    """Walk each connected pixel edge once, continuing straight at junctions."""
    rows, cols = np.nonzero(np.asarray(sketch) == 0)
    neighbors = {point: set() for point in zip(cols.tolist(), rows.tolist())}
    for x, y in neighbors:
        for dx, dy in ((1, 0), (0, 1), (1, 1), (-1, 1)):
            other = x + dx, y + dy
            if other not in neighbors:
                continue
            # Three pixels meeting at a right angle have no diagonal shortcut.
            if dx and dy and ((x + dx, y) in neighbors or (x, y + dy) in neighbors):
                continue
            neighbors[x, y].add(other)
            neighbors[other].add((x, y))

    # Start open lines at their tips, then pick up loops and remaining branches.
    tips = [point for point, links in neighbors.items() if len(links) == 1]
    for start in [*tips, *neighbors]:
        while neighbors[start]:
            path = [start]
            current = start
            while neighbors[current]:
                choices = neighbors[current]
                if len(path) == 1 or len(choices) == 1:
                    following = min(choices)
                else:
                    dx = current[0] - path[-2][0]
                    dy = current[1] - path[-2][1]

                    def alignment(point):
                        nx, ny = point[0] - current[0], point[1] - current[1]
                        return (dx * nx + dy * ny) / (nx * nx + ny * ny) ** .5, point

                    following = max(choices, key=alignment)
                neighbors[current].remove(following)
                neighbors[following].remove(current)
                path.append(following)
                current = following
            yield np.array(path, dtype=np.int32)


def stroke_paths(sketch):
    mm_per_pixel = image_scale(sketch.size)
    paths = []
    for line in trace_lines(sketch):
        length_pixels = np.linalg.norm(np.diff(line, axis=0), axis=1).sum()
        if length_pixels * mm_per_pixel < 1.5:
            continue
        points = approximate_polygon(line, tolerance=.20 / mm_per_pixel)
        if np.any(points != points[0]):
            paths.append(points.tolist())
    if not paths:
        raise ValueError('no drawable lines found. Try a picture with stronger outlines.')

    # Visit the nearest available endpoint after each lift. Pixel distances are
    # proportional to physical distances because the page fit is uniform.
    ends = np.array([[p[0], p[-1]] for p in paths], dtype=float)
    current = (0, 0)
    ordered = []
    for index in range(len(paths)):
        distances = np.sum((ends - current) ** 2, axis=2)
        path_index, reverse = divmod(int(np.argmin(distances)), 2)
        points = paths[path_index]
        if reverse:
            points.reverse()
        ordered.append({'color': 'black', 'label': f'sketch-{index:03d}', 'points': points})
        current = points[-1]
        ends[path_index] = np.inf
    return ordered


def write_output(path, data):
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as output:
        output.write(data)
        output.close()
        Path(output.name).replace(path)


def prepare(source, directory, method='codex'):
    source, directory = Path(source), Path(directory)
    output_names = ['sketch.png', 'strokes.json']
    if method in ('codex', 'openai'):
        output_names.append('generated.png')
    if source.resolve() in {(directory / name).resolve() for name in output_names}:
        raise ValueError('choose an output directory separate from the input image')
    if method in ('codex', 'openai'):
        if method == 'codex':
            from .codex_sketch import generate_line_art
        else:
            from .openai_sketch import generate_line_art

        photo = read_image(source, 1536)
        directory.mkdir(parents=True, exist_ok=True)
        generated = generate_line_art(photo)
        write_output(directory / 'generated.png', generated)
        sketch = line_centers(BytesIO(generated))
    elif method == 'line-art':
        sketch = line_centers(source)
    else:
        raise ValueError(f'unknown sketch method: {method}')
    strokes = stroke_paths(sketch)
    plan = {'version': 1, 'image_size': sketch.size, 'strokes': strokes}
    directory.mkdir(parents=True, exist_ok=True)
    png = BytesIO()
    sketch.save(png, format='PNG')
    write_output(directory / 'sketch.png', png.getvalue())
    write_output(directory / 'strokes.json', (json.dumps(plan) + '\n').encode('utf-8'))
    print(f"Saved {directory / 'sketch.png'} and {len(strokes)} black strokes in {directory / 'strokes.json'}.")
