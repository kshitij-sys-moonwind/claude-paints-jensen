"""Ask the Images API to redraw a supplied photograph for a single pen."""
import base64
import os
from io import BytesIO

from PIL import Image


PROMPT = (
    "Edit the supplied photo into a minimal black contour drawing a person could copy "
    "with a single felt-tip pen. Keep the proportions, crop and recognizable silhouette. "
    "Choose the one or two cues that give this particular image its meaning. For a person, "
    "read the expression and gesture from the photo. If they smile, carry the smile in "
    "the sweep and lifted corners of the mouth. Keep a serious expression when present. "
    "Show a distinctive pose such as folded arms with just the main overlap. "
    "Treat hair and clothing as simple outer shapes. Leave out individual teeth, strands, "
    "fabric folds, shadows and texture. Use smooth single black lines and open white space. "
    "The sketch will fit within about 9.5 by 9.8 cm on portrait A6 paper with a 0.85 mm pen. "
    "Keep the original framing. Every mark must work as a path "
    "for that pen to move along. For an open eye, use a light upper-lid curve and a short "
    "open U-shaped iris placed in the direction of the gaze. Leave white space inside the U "
    "and between the eye, brow and any glasses. For a squint or a closed eye, a single "
    "curved stroke can carry the expression. Preserve the tilt and openness of each eye. "
    "Use the same single-width line for every mark. Turn any essential dark dot into an "
    "open curve or short dash at least 2 mm long on paper, with a pen-width of white space "
    "to the next line. Omit tiny incidental dots, solid pupils, filled shapes and highlights. "
    "Return only the sketch on white."
)


def generate_line_art(photo):
    if not os.environ.get('OPENAI_API_KEY'):
        raise ValueError('set OPENAI_API_KEY in your environment to use the OpenAI sketch method')
    try:
        from openai import APIError, APIStatusError, OpenAI
    except ModuleNotFoundError as exc:
        if exc.name != 'openai':
            raise
        raise RuntimeError('install the OpenAI client with python -m pip install -e ".[openai]"') from exc

    upload = BytesIO()
    photo.save(upload, format='PNG')
    try:
        with OpenAI(max_retries=0) as client:
            result = client.images.edit(
                model='gpt-image-2', image=('photo.png', upload.getvalue(), 'image/png'),
                prompt=PROMPT, quality='medium', size='auto', output_format='png',
            )
    except APIStatusError as exc:
        raise RuntimeError(f'OpenAI image edit failed (HTTP {exc.status_code}, {exc.code or "see API dashboard"})') from exc
    except APIError as exc:
        raise RuntimeError('could not complete the OpenAI image edit. Check the connection and API dashboard.') from exc
    if not result.data or not result.data[0].b64_json:
        raise ValueError('the image edit returned no sketch')
    data = base64.b64decode(result.data[0].b64_json, validate=True)
    with Image.open(BytesIO(data), formats=('PNG',)) as generated:
        generated.verify()
    return data
