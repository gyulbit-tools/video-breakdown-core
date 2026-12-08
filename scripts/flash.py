r"""List short flashes by comparing their brightness with neighbouring frames.
Usage: flash.py <workdir> [--video src.mp4] [--rise 12] [--flash-max 0.13]

The selected video (default <workdir>\src.mp4) supplies both the display PTS and
the measured 8-bit mean luma of V:0. No work-folder logs are read. Exit 1 stops
on input checks such as track layout, the picture-to-file start offset, and
the display timeline. Absolute start and audio start are checked by timecheck.py.
No decoded picture frames, invalid arguments or failed brightness measurements
give exit 2.

A flash is a run whose dimmest frame exceeds the brightness before and after it
by more than --rise. The baseline uses the immediately preceding frame (even
inside a previous flash, so a fading tail is not counted twice) and the nearest
earlier frame outside recognized flashes, if one exists from frame three onward.
Candidates can start at frame three and need a following darker frame. Videos
with fewer than four frames are skipped.

Standard output gives the time since the first displayed frame, frame count and
brightness rise. Duration is measured from the first bright frame's PTS to
the following darker frame's PTS and must be at most --flash-max seconds on the
selected video's timeline. A CFR copy can move boundaries and change which
candidates meet the cap.
Cuts, lightning and text inversion can also be detected. Inspect the candidates
in the video or in frame-by-frame images.
"""
import argparse
from decimal import Decimal, InvalidOperation
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys


_rules_spec = spec_from_file_location('vbrules', Path(__file__).resolve().with_name('vbrules.py'))
rules = module_from_spec(_rules_spec)
_rules_spec.loader.exec_module(rules)


def flash_events(levels, display, rise, limit):
    levels = [x if isinstance(x, Decimal) else Decimal(str(x)) for x in levels]
    rise = rise if isinstance(rise, Decimal) else Decimal(str(rise))
    ticks = display.timestamps
    max_ticks = int(limit / display.time_base)
    lit = set()
    start = 2
    while start < len(levels) - 1:
        base = levels[start - 1]
        earlier = start - 2
        while earlier in lit:
            earlier -= 1
        if earlier >= 2:
            base = max(base, levels[earlier])

        lowest = highest = levels[start]
        next_start = start + 1
        for stop in range(start + 1, len(levels)):
            if ticks[stop] - ticks[start] > max_ticks or lowest - base <= rise:
                break
            surround = max(base, levels[stop])
            if lowest - surround > rise:
                time = (ticks[start] - ticks[0]) * display.time_base
                yield float(time), stop - start, highest - surround, highest
                lit.update(range(start, stop))
                next_start = stop
                break
            lowest = min(lowest, levels[stop])
            highest = max(highest, levels[stop])
        start = next_start


def main():
    ap = argparse.ArgumentParser(description="Report short brightness flashes on the selected video's timeline.",
                                 epilog='Exit 0 on analysis or a short-clip skip. Exit 1 on input checks '
                                        '(including track layout, relative picture start and timeline). '
                                        'Exit 2 on invalid arguments, no decoded frames or failed measurements.')
    ap.add_argument('workdir')
    ap.add_argument('--video', help='source video (default: workdir/src.mp4)')
    ap.add_argument('--rise', default='12', help='brightness rise must exceed this value (default: 12)')
    ap.add_argument('--flash-max', default='0.13',
                    help='maximum displayed duration in seconds (default: 0.13). A CFR copy can change candidates')
    a = ap.parse_args()
    try:
        flash_limit = rules.rational(a.flash_max)
        float(flash_limit)
    except (ValueError, ZeroDivisionError, OverflowError):
        ap.error('--flash-max must be a finite positive time')
    if flash_limit <= 0:
        ap.error('--flash-max must be a finite positive time')
    try:
        a.rise = Decimal(a.rise)
    except InvalidOperation:
        ap.error('--rise must be finite and nonnegative')
    if not a.rise.is_finite() or a.rise < 0:
        ap.error('--rise must be finite and nonnegative')

    if a.video == '':
        ap.error('--video must not be empty')
    video = a.video if a.video is not None else str(Path(a.workdir) / 'src.mp4')
    display = rules.analysis_display(video, 'flash.py')
    try:
        _, levels = rules.frame_measures(video, display, scene=False)
    except rules.VideoError as exc:
        print(f'STOP: {exc}', file=sys.stderr)
        return 2
    if len(levels) < 4:
        print(f'the video has only {len(levels)} frames, so the flash check is skipped: short brightness flashes 0')
        return 0
    events = list(flash_events(levels, display, a.rise, flash_limit))
    print(f'fps~{float(display.fps):.1f} rise>{a.rise:g} max {a.flash_max}s: short brightness flashes {len(events)}')
    for time, count, delta, peak in events:
        print(f'{time:8.3f}  {count} fr  +{delta:.17g}  maxY={peak:.17g}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
