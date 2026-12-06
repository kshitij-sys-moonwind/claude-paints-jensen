import argparse
from pathlib import Path
from .path import A6_MM, COLORS, SIZE


def template(path):
    dest=Path(path);dest.parent.mkdir(parents=True,exist_ok=True)
    origin_x, origin_y = 80., 50.
    sheet_x, sheet_y = (origin_x, origin_y) + (SIZE - A6_MM) / 2
    content=['<svg xmlns="http://www.w3.org/2000/svg" width="297mm" height="210mm" viewBox="0 0 297 210">',
             '<g font-family="sans-serif" fill="#222"><text x="50" y="15" font-size="5">SO-101 registration sheet</text>',
             '<text x="50" y="22" font-size="3.3">Landscape A4 · print at 100% · verify 136 × 108 mm between outer crosses</text>',
             f'<rect x="{sheet_x:g}" y="{sheet_y:g}" width="{A6_MM[0]:g}" height="{A6_MM[1]:g}" '
             'fill="none" stroke="#777" stroke-width=".25" stroke-dasharray="2 1"/>',
             '<text x="80" y="188" font-size="3.5">Align the edges of the portrait A6 sheet with the dashed outline.</text>']
    for r in range(3):
        for c in range(3):
            x,y=origin_x+c*SIZE[0]/2,origin_y+r*SIZE[1]/2
            content.append(f'<path d="M{x-3} {y}h6 M{x} {y-3}v6" stroke="black" stroke-width=".24"/>')
            content.append(f'<text x="{x+3.5}" y="{y-2}" font-size="3">R{r+1}C{c+1}</text>')
    dest.write_text('\n'.join([*content,'</g></svg>'])+'\n', encoding='utf-8');print(dest)


def main():
    cli=argparse.ArgumentParser(prog='python -m portrait')
    sub=cli.add_subparsers(dest='command',required=True)
    sketch = sub.add_parser('sketch', help='turn a photograph into black pen strokes')
    sketch.add_argument('image', type=Path, help='source JPEG, PNG or WebP')
    sketch.add_argument('--method', choices=('codex', 'openai', 'line-art'), default='codex',
                        help='use signed-in Codex (default), use the Images API, or trace existing ink')
    sketch.add_argument('--simulate', action='store_true', help='replay the resulting strokes in the SO-101 simulator')
    sketch.add_argument('--out', type=Path, default=Path('out/sketch'), help='directory for sketch.png and strokes.json')
    sim=sub.add_parser('sim',help='replay all strokes on the MuJoCo follower');sim.add_argument('--out',default='out/sim')
    plan_help = 'strokes.json from the sketch command (default: the Jensen portrait)'
    sim.add_argument('--plan', type=Path, help=plan_help)
    guide=sub.add_parser('template',help='write printable registration sheet');guide.add_argument('--out',default='out/registration.svg')
    for name in ('teach','run','release'):
        p=sub.add_parser(name)
        p.add_argument('--id',required=True);p.add_argument('--port',required=name!='run')
        p.add_argument('--no-gripper', dest='use_gripper', action='store_false', default=None,
                       help='force five-motor mode (default comes from portrait/hardware.toml)')
        p.add_argument('--calibration-dir', type=Path,
                       help='directory containing the LeRobot motor calibration for this robot ID')
        if name!='release':p.add_argument('--color',required=True,choices=COLORS)
        if name=='release':p.add_argument('--supported',action='store_true')
        if name=='run':
            p.add_argument('--plan', type=Path, help=plan_help)
            p.add_argument('--mode',required=True,choices=['air','swatch','draw'])
            p.add_argument('--start',type=int,default=0);p.add_argument('--count',type=int,default=1)
            p.add_argument('--execute',action='store_true')
    args=cli.parse_args()
    try:
        if args.command=='sketch':
            from .sketch import prepare
            prepare(args.image, args.out, args.method)
            if args.simulate:
                from .sim import run
                run(args.out / 'sim', args.out / 'strokes.json')
        elif args.command=='template':template(args.out)
        elif args.command=='sim':
            from .sim import run
            run(args.out, args.plan)
        else:
            from . import hardware
            {'teach':hardware.teach,'run':hardware.run,'release':hardware.release}[args.command](args)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        cli.exit(1,f'Stopped: {exc}\n')

if __name__=='__main__':main()
