"""Generate the sketch through the operator's signed-in Codex CLI."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from .openai_sketch import PROMPT


def generate_line_art(photo):
    executable = shutil.which('codex')
    if not executable:
        raise RuntimeError('install the Codex CLI and run codex login with your ChatGPT account')

    with TemporaryDirectory(prefix='portrait-image-') as scratch:
        folder = Path(scratch)
        photo.save(folder / 'reference.png')
        schema = {'type': 'object', 'properties': {'image_path': {'type': 'string'}},
                  'required': ['image_path'], 'additionalProperties': False}
        (folder / 'schema.json').write_text(json.dumps(schema), encoding='utf-8')
        prompt = (
            'Use the built-in image generation tool on the attached photo. ' + PROMPT +
            ' In the final JSON return the absolute saved PNG path reported by the tool. '
            'Use only the image tool. If generation fails, return an empty image_path.'
        )
        print('Generating the ink sketch with your signed-in Codex CLI...', flush=True)
        command = [executable, 'exec', '--sandbox', 'read-only', '--skip-git-repo-check',
                   '--enable', 'image_generation', '--image', 'reference.png',
                   '--output-schema', 'schema.json', '--output-last-message', 'result.json', '-']
        result = subprocess.run(command, cwd=folder, input=prompt, text=True, encoding='utf-8',
                                errors='replace', stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if result.returncode:
            reason = result.stderr.strip().splitlines()
            detail = reason[-1][:400] if reason else f'exit code {result.returncode}'
            raise RuntimeError(f'Codex image generation failed. Check codex login status. {detail}')
        reply = json.loads((folder / 'result.json').read_text(encoding='utf-8'))
        if not reply.get('image_path'):
            raise RuntimeError('Codex returned no image. Check image generation access and usage limits.')
        path = Path(reply['image_path']).resolve()
        codex_home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
        if not path.is_relative_to((codex_home / 'generated_images').resolve()):
            raise ValueError('Codex returned a file outside its generated images directory')
        with Image.open(path, formats=('PNG',)) as image:
            image.verify()
        return path.read_bytes()
