import base64
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import chdir, nullcontext
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch
import numpy as np
from PIL import Image, ImageDraw
from portrait import hardware
from portrait.__main__ import main
from portrait.model import JOINTS, forward, inverse
from portrait.path import SIZE, check_grid, selection, strokes, trajectory, virtual_grid
from portrait.sim import run


class RecordingBus:
    """Echo goals as measurements, or freeze to simulate a blocked joint."""
    def __init__(self,q,frozen=False):
        self.q=dict(zip(JOINTS,q));self.frozen=frozen
        self.enabled=False;self.writes=[]
    def sync_read(self,name,motors,**kwargs):
        return self.q.copy()
    def read(self,name,joint,**kwargs):
        return int(self.enabled) if name=='Torque_Enable' else 0
    def sync_write(self,name,values,**kwargs):
        self.writes.append(values.copy())
        if not self.frozen:self.q.update(values)
    def enable_torque(self,joints):
        self.enabled=True


class Reproduction(unittest.TestCase):
    def test_image_to_simulation_and_motor_batch(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            image = Image.new('RGBA', (180, 90), (0, 0, 0, 0))
            draw = ImageDraw.Draw(image)
            draw.rectangle((15, 12, 50, 62), outline='black', width=3)
            draw.ellipse((95, 30, 135, 70), outline='black', width=3)
            image.save('source.png')
            with patch('sys.argv', ['portrait', 'sketch', 'source.png', '--method', 'line-art', '--out', 'picture']):
                main()
            plan_file = 'picture/strokes.json'
            with Image.open('picture/sketch.png') as sketch:
                self.assertEqual(sketch.size, image.size)
                self.assertEqual(sketch.getextrema(), (0, 255))
            plan = strokes(plan_file)
            self.assertEqual([s[0] for s in plan], ['black', 'black'])
            for _, _, points in plan:
                np.testing.assert_array_equal(points[0], points[-1])
            with patch('sys.argv', ['portrait', 'sim', '--plan', plan_file, '--out', 'sim']):
                main()
            with np.load('sim/trajectory.npz') as replay:
                ink = replay['drawing']
                self.assertTrue(replay['contact'][ink].all())
                self.assertEqual(set(replay['stroke'][ink]), {0, 1})
                self.assertGreater(replay['paper_mm'][ink].min(), 5.)

            grid = virtual_grid()
            profile = Path('local/test_arm/black.json')
            profile.parent.mkdir(parents=True)
            profile.write_text(json.dumps(dict(schema=1, source='hand-taught', id='test_arm',
                                               color='black', calibration='test', grid=grid.tolist())))
            bus = RecordingBus(grid[1, 0, 0])
            batch = ['portrait', 'run', '--plan', plan_file, '--id', 'test_arm', '--port', 'offline',
                     '--color', 'black', '--mode', 'draw', '--start', '1', '--count', '1', '--execute']
            with patch('portrait.hardware.connection', return_value=nullcontext((bus, 'test', np.full(5, 180)))), \
                    patch('portrait.hardware.time.sleep'), patch('sys.argv', batch):
                main()
            log = next((profile.parent / 'logs').glob('*.jsonl'))
            entries = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(entries[0]['labels'], [plan[1][1]])
            self.assertEqual(Path(entries[0]['plan']), Path(plan_file))
            self.assertTrue(any(entry.get('ink') for entry in entries))
            self.assertTrue(entries[-1]['completed'])
            self.assertTrue(bus.writes)

    def test_image_plan_preserves_framing_and_rejects_bad_coordinates(self):
        with tempfile.TemporaryDirectory() as directory:
            plan_file = Path(directory) / 'strokes.json'
            record = dict(color='black', label='upper left', points=[[0, 0], [50, 0], [50, 50]])
            plan = dict(version=1, image_size=[201, 101], strokes=[record])
            plan_file.write_text(json.dumps(plan))
            xy = strokes(plan_file)[0][2] * SIZE
            np.testing.assert_allclose(xy, [[20.925, 30.4625], [44.4625, 30.4625], [44.4625, 54.]])
            for bad in ([[0, 0], [201, 50]], [[0, 0], [0, float('nan')]], [[0, 0]], [], [[0, 0], [0, 0]]):
                with self.subTest(points=bad), self.assertRaises(ValueError):
                    record['points'] = bad
                    plan_file.write_text(json.dumps(plan))
                    strokes(plan_file)

    def test_a6_fit_for_edge_to_edge_sketches(self):
        paper_mm = np.array([105., 148.])
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            cases = [((501, 51), (94.15, 9.415)), ((51, 501), (9.715, 97.15)), ((201, 201), (94.15, 94.15))]
            for (width, height), expected_span_mm in cases:
                with self.subTest(size=(width, height)):
                    corners = [[0, 0], [width-1, 0], [width-1, height-1], [0, height-1], [0, 0]]
                    record = dict(color='black', label='frame', points=corners)
                    plan_file = folder / 'strokes.json'
                    plan_file.write_text(json.dumps(dict(version=1, image_size=[width, height], strokes=[record])))
                    run(folder, plan_file)
                    with np.load(folder / 'trajectory.npz') as replay:
                        ink = np.flatnonzero(replay['drawing'])
                        self.assertTrue(len(ink) and replay['contact'][ink].all())
                        points = replay['paper_mm'][np.union1d(ink-1, ink)]
                    lo, hi = points.min(axis=0), points.max(axis=0)
                    np.testing.assert_allclose(lo + hi, paper_mm, atol=.001)
                    np.testing.assert_allclose(hi-lo, expected_span_mm, atol=.001)
                    self.assertTrue(np.all(np.minimum(lo, paper_mm-hi) >= 5 + .85/2 - .001))
                    with Image.open(folder / 'portrait.png') as page:
                        np.testing.assert_allclose(np.array(page.size) / page.info['dpi'] * 25.4, paper_mm, atol=.01)
                        rows, cols = np.nonzero(np.asarray(page)[:, :, 0] < 128)
                        border = min(rows.min(), cols.min(), page.height-1-rows.max(), page.width-1-cols.max())
                        self.assertGreaterEqual(border, 34)  # 5 mm at 7 px/mm, allowing pixel rounding.

    def test_wide_stroke_on_oversized_taught_grid_is_rejected(self):
        grid = virtual_grid()
        xyz = forward(grid.reshape(-1, 5)).reshape(2, 3, 3, 3)
        center_y = xyz[0, 1, 1, 1]
        xyz[..., 1] = center_y + 1.18 * (xyz[..., 1] - center_y)
        stretched = inverse(xyz.reshape(-1, 3), grid.reshape(-1, 5)).reshape(grid.shape)
        check_grid(stretched)
        stroke = [('black', 'wide line', np.array([[.16, .5], [.84, .5]]))]
        for air in (False, True):
            with self.subTest(air=air), self.assertRaisesRegex(ValueError, 'A6 sheet edge'):
                trajectory(stroke, stretched, air=air)

    def test_blank_photo_has_no_drawable_plan(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            Image.new('RGB', (120, 80), 'white').save('blank.jpg')
            with patch('sys.argv', ['portrait', 'sketch', 'blank.jpg', '--method', 'line-art']), self.assertRaises(SystemExit):
                main()
            self.assertFalse(Path('out/sketch/strokes.json').exists())

    def test_codex_photo_to_replay_without_api_key(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            original = Image.new('RGB', (120, 80), 'blue')
            original.save('photo.png')
            codex_home = Path(directory) / 'codex home'
            generated = codex_home / 'generated_images' / 'session' / 'drawing.png'
            generated.parent.mkdir(parents=True)
            drawing = Image.new('L', original.size, 'white')
            ImageDraw.Draw(drawing).line([(10, 40), (110, 40)], fill='black', width=3)
            drawing.save(generated)

            def signed_in_edit(command, *, cwd, **kwargs):
                with Image.open(cwd / command[command.index('--image') + 1]) as attached:
                    self.assertEqual(attached.getpixel((0, 0)), (0, 0, 255))
                response = cwd / command[command.index('--output-last-message') + 1]
                response.write_text(json.dumps({'image_path': str(generated)}), encoding='utf-8')
                return SimpleNamespace(returncode=0)

            with patch.dict(os.environ, OPENAI_API_KEY='', CODEX_HOME=str(codex_home)), \
                    patch('portrait.codex_sketch.shutil.which', return_value='codex'), \
                    patch('portrait.codex_sketch.subprocess.run', side_effect=signed_in_edit), \
                    patch('sys.argv', ['portrait', 'sketch', 'photo.png', '--simulate']):
                main()
            out = Path('out/sketch')
            self.assertEqual((out / 'generated.png').read_bytes(), generated.read_bytes())
            self.assertEqual(len(strokes(out / 'strokes.json')), 1)
            with np.load(out / 'sim/trajectory.npz') as replay:
                ink = replay['drawing']
                self.assertTrue(ink.any())
                self.assertTrue(replay['contact'][ink].all())

    def test_openai_edit_and_local_retrace_share_the_centerline(self):
        try:
            from openai import OpenAI
        except ModuleNotFoundError:
            self.skipTest('optional OpenAI client unavailable')
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            Image.new('RGB', (100, 60), 'green').save('input.jpg')
            drawing = Image.new('L', (100, 60), 'white')
            ImageDraw.Draw(drawing).line([(10, 30), (90, 30)], fill='black', width=7)
            raw = BytesIO()
            drawing.save(raw, format='PNG')
            payload = base64.b64encode(raw.getvalue()).decode()
            with patch.dict(os.environ, OPENAI_API_KEY='offline-test'), patch(
                'openai.OpenAI', spec=OpenAI
            ) as client, patch('sys.argv', ['portrait', 'sketch', 'input.jpg', '--method', 'openai']):
                edit = client.return_value.__enter__.return_value.images.edit
                edit.return_value = SimpleNamespace(data=[SimpleNamespace(b64_json=payload)])
                main()
                request = edit.call_args.kwargs
                self.assertEqual(request['model'], 'gpt-image-2')
                self.assertEqual(request['image'][2], 'image/png')
                with Image.open(BytesIO(request['image'][1])) as uploaded:
                    self.assertEqual(uploaded.size, (100, 60))
            out = Path('out/sketch')
            self.assertEqual((out / 'generated.png').read_bytes(), raw.getvalue())
            plan = json.loads((out / 'strokes.json').read_text())
            self.assertEqual(len(plan['strokes']), 1)
            points = np.array(plan['strokes'][0]['points'])
            self.assertGreater(np.ptp(points[:, 0]), 70)
            self.assertLessEqual(np.abs(points[:, 1] - 30).max(), 1)
            with patch.dict(os.environ, OPENAI_API_KEY=''), patch(
                'sys.argv', ['portrait', 'sketch', str(out / 'generated.png'), '--method', 'line-art', '--out', 'repeat']
            ):
                main()
            self.assertEqual((out / 'strokes.json').read_bytes(), Path('repeat/strokes.json').read_bytes())

    def test_motor_selection_and_calibration(self):
        try:
            from lerobot.robots.so_follower import SO101Follower, SO101FollowerConfig
        except ModuleNotFoundError as exc:
            self.skipTest(f'optional hardware dependency unavailable: {exc.name}')
        config = SO101FollowerConfig(id='test_arm', port='offline')
        arm = {name: dict(id=i, drive_mode=0, homing_offset=0, range_min=100, range_max=3900)
               for i, name in enumerate(JOINTS, 1)}
        full = {**arm, 'gripper': dict(arm['wrist_roll'], id=6)}
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            calibration_file = directory / 'test_arm.json'
            config.calibration_dir = directory
            bus_type = type(SO101Follower(config).bus)
            with patch.object(bus_type, 'connect') as connect, patch.object(
                bus_type, 'is_calibrated', new_callable=PropertyMock, return_value=True
            ):
                cases = [(True, full)]
                if hasattr(config, 'use_gripper'):
                    cases.extend([(None, arm), (None, full), (False, arm)])
                for use_gripper, saved in cases:
                    with self.subTest(use_gripper=use_gripper, saved=list(saved)):
                        calibration_file.write_text(json.dumps(saved))
                        expected = full if use_gripper else arm
                        with hardware.connection('offline', 'test_arm', use_gripper=use_gripper,
                                                 calibration_dir=directory) as (bus, digest, limits):
                            self.assertEqual(set(bus.motors), set(expected))
                            self.assertEqual(set(bus.ids), {v['id'] for v in expected.values()})
                            self.assertEqual(digest, hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest())
                            self.assertEqual(len(limits), len(JOINTS))
                        self.assertEqual(json.loads(calibration_file.read_text()), saved)
                connect.reset_mock()
                calibration_file.write_text(json.dumps({k:v for k,v in arm.items() if k != 'wrist_roll'}))
                with self.assertRaisesRegex(ValueError, 'calibrate this follower'):
                    with hardware.connection('offline', 'test_arm', use_gripper=not hasattr(config, 'use_gripper'),
                                             calibration_dir=directory):
                        self.fail('accepted an incomplete arm calibration')
                connect.assert_not_called()

    def test_hardware_commands_use_saved_configuration(self):
        for command, options in [('teach', ['--color', 'black']), ('run', ['--color', 'black', '--mode', 'air']),
                                 ('release', ['--supported'])]:
            with self.subTest(command=command), patch.object(hardware, command) as dispatch, patch(
                'sys.argv', ['portrait', command, '--id', 'wrist_pen', '--port', 'offline', *options]
            ):
                main()
                self.assertIsNone(dispatch.call_args.args[0].use_gripper)

    def test_archive_and_full_replay(self):
        data=Path(__file__).resolve().parents[1]/'portrait/strokes.json'
        self.assertEqual(hashlib.sha256(data.read_bytes().replace(b'\r\n', b'\n')).hexdigest(),
                         'a587394c46f1e867bdfaffb51ffd5747519973fd28331bb379ede13e264e05f0')
        with tempfile.TemporaryDirectory() as directory:
            run(directory)
            with np.load(Path(directory)/'trajectory.npz') as record:
                self.assertEqual(set(record['stroke'][record['drawing']]),set(range(271)))
                self.assertTrue(record['contact'][record['drawing']].all())
                self.assertFalse(record['contact'][0] or record['contact'][-1])
                np.testing.assert_allclose(record['joint_degrees'][0],record['joint_degrees'][-1])

    def test_grid_and_air(self):
        grid=virtual_grid()
        path=selection('orange',0,45)
        _,h,ink,_=trajectory(path,grid,air=True)
        self.assertGreaterEqual(h[:,2].min(),.6);self.assertFalse(ink.any())
        for wrong in [grid[::-1],grid[:,:,::-1],np.zeros_like(grid),np.full_like(grid,np.nan)]:
            with self.assertRaises(ValueError):check_grid(wrong)
        with self.assertRaises(ValueError):selection('black',152,2)
        with self.assertRaises(ValueError):selection('green',-1,1)

    def test_motor_driver(self):
        q,_,ink,ids=trajectory(selection('black',0,2),virtual_grid())
        bus=RecordingBus(q[0]);log=StringIO()
        with patch('portrait.hardware.time.sleep'):
            hardware.follow(bus,q,ink,ids,log)
        self.assertTrue(bus.enabled);self.assertIn('"stroke": 1',log.getvalue())
        self.assertTrue(all(set(goal)==set(JOINTS) for goal in bus.writes))
        np.testing.assert_allclose(list(bus.q.values()),q[-1],atol=.7)
        misplaced=RecordingBus(q[0]+6)
        with patch('portrait.hardware.time.sleep'),self.assertRaises(ValueError):
            hardware.follow(misplaced,q,ink,ids,StringIO())
        self.assertFalse(misplaced.writes)

    def test_stall_holds_measured_pose(self):
        q=virtual_grid()[1,0,0];bus=RecordingBus(q,frozen=True)
        import itertools
        clock=itertools.count(0,.2)
        with patch('portrait.hardware.time.sleep'),patch('portrait.hardware.time.monotonic',side_effect=lambda:next(clock)),self.assertRaisesRegex(RuntimeError,'timeout'):
            hardware.follow(bus,np.stack([q,q+4]),[False,True],[-1,0],StringIO())
        np.testing.assert_allclose(list(bus.writes[-1].values()),q)
