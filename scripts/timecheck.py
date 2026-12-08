"""Check the decoded picture timeline and normalise it when needed.

Run timecheck.py <video> after preparing the source. Exit 0 means it can be
used as is, 3 means normalisation is needed, and 2 means a read or fix error.
The check decodes V:0 to EOF and asks whether the file may be analysed on
the nominal time axis n / fps of the stream frame rate (avg_frame_rate). The
timeline rule is vbrules.timeline_verdict, the one cuts.py and flash.py apply
to the video they open: avg_frame_rate and r_frame_rate within 0.5%; every
pts within one frame of n / fps from the first displayed frame; the reported
display end (last pts plus the decoded duration of the last frame) within one
frame of N / fps; and every display length (each pts interval and the last
duration) from half a frame to two frames, both limits included, compared in
exact fractions. A multi-frame video whose decoder does not report the last
frame's duration cannot be judged at its end; that and every failed limit are
VFR reasons (exit 3, --fix makes a constant-frame-rate copy). It also checks
track layout and the picture start against zero, the file start and the first
decoded audio sample when there is audio.
The reported last duration and the display end are checked even for a single
frame. An unreported duration is allowed on a single frame, whose frame
intervals cannot be observed.
The audio start is the timestamp of the first decoded a:0 sample (after the
decoder drops encoder priming; not a packet time or the container start_time,
which can be missing or filled with 0). The track count decides whether audio
exists: no track prints "audio none", and a track whose first decoded sample
time cannot be read prints "audio unknown" and is a START reason (exit 3).

--fix validates and publishes a zero-start CFR .mkv with lossless FFV1 in the
source pixel format, retaining V:0 and a:0. FFV1 does not accept legacy
full-range yuvj formats under this exact pixel-format requirement. The copy
can repeat a picture at the selected or estimated rate. Rounding to the CFR
grid can move display boundaries and change which flashes meet a duration
cap. Every source frame must have a verified slot.
Before publication it checks every display interval, the source frame
number actually sent to the encoder for each slot, and decoded picture
hashes (including alpha) and frame metadata. HDR10+ dynamic metadata is
unsupported by the fix. One-picture copies keep the shifted audio
through its end. Use the original intervals when analysing cadence.
"""
import os, sys, argparse, subprocess, statistics as st
import json
import re
import signal
import tempfile
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from itertools import chain
from threading import current_thread, main_thread

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_rules_spec = spec_from_file_location('vbrules', Path(__file__).resolve().with_name('vbrules.py'))
rules = module_from_spec(_rules_spec)
_rules_spec.loader.exec_module(rules)

PICTURE_TAGS = {
    'color_range': '-color_range',
    'color_space': '-colorspace',
    'color_transfer': '-color_trc',
    'color_primaries': '-color_primaries',
    'bits_per_raw_sample': '-bits_per_raw_sample',
}


# These input properties must stay constant for the fixed encoder configuration.
ENCODER_PROPERTIES = ('width', 'height', 'pix_fmt', 'color_range', 'color_space',
                      'color_transfer', 'color_primaries', 'sample_aspect_ratio')
FRAME_EXCLUSIONS = {
    # A fresh stream is numbered in the new container.
    'stream_index',
    # Packet location and compressed size belong to the original byte stream.
    'pkt_pos', 'pkt_size',
    # Coding type, key frames and the decoder's coding flags describe the old codec/GOP.
    'codec_name', 'key_frame', 'pict_type', 'lossless',
    # Presentation timestamps and durations are checked separately on the CFR grid.
    'pts', 'pts_time', 'best_effort_timestamp', 'best_effort_timestamp_time',
    'duration', 'duration_time',
    # Decode timestamps depend on codec reordering and container packet order.
    'pkt_dts', 'pkt_dts_time',
}
# User data such as the encoder identification has no effect on decoded
# pixels, brightness or display. FFV1 does not carry it and ffprobe reports
# only the type, so it cannot be compared by payload.
SIDE_DATA_EXCLUSIONS = {'H.26[45] User Data Unregistered SEI message'}
HDR10_PLUS_TYPES = {'HDR Dynamic Metadata SMPTE2094-40 (HDR10+)', 'HDR10+ Dynamic Metadata (SMPTE 2094-40)'}
DECODERS_WITH_ALPHA = {'vp8': 'libvpx', 'vp9': 'libvpx-vp9'}
# ffprobe 9.0.1 prints both light levels, the active format byte, and the
# mastering primaries and luminance when their presence flags are set.
# Other side data needs evidence of full reporting, not just a name or size.
# https://github.com/FFmpeg/FFmpeg/blob/n9.0.1/fftools/ffprobe.c#L1441-L1484
MASTERING_PRIMARIES = {f'{name}_{axis}' for name in ('red', 'green', 'blue', 'white_point') for axis in 'xy'}
MASTERING_LUMINANCE = {'min_luminance', 'max_luminance'}
SIDE_DATA_FIELDS = {
    'Active format description': ({'active_format'},),
    'Content light level metadata': ({'max_content', 'max_average'},),
    'Mastering display metadata': (MASTERING_PRIMARIES, MASTERING_LUMINANCE,
                                   MASTERING_PRIMARIES | MASTERING_LUMINANCE),
}
SIGNED_INTEGER = r'[+-]?\d(?:_?\d)*'
RATIO = re.compile(rf'({SIGNED_INTEGER})\s*/\s*({SIGNED_INTEGER})')
DECIMAL_NUMBER = re.compile(rf'[+-]?(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?|\.\d(?:_?\d)*)(?:[eE]{SIGNED_INTEGER})?')
FRAME_STAT_PREFIX = 'timecheck-frame '
UNREPORTED = (None, 'unknown', 'unspecified', 'N/A')
DISPLAY_TRANSFORMS = ('displaymatrix', 'displayorientation', 'displayrotation', 'displaytransform',
                      'spherical', 'stereo3d', 'panscan', 'framecropping', 'dolbyvision', 'dovi')


def die(msg):
    print(f'ERROR: {msg}', file=sys.stderr)
    raise SystemExit(2)


def probe(path, info=None, *, correspondence=False):
    if info is None:
        info = rules.track_info(path)
    picture = info['picture']
    if picture is None:
        raise rules.VideoError(f'no moving-picture video track: {path}')
    if correspondence:
        display, frames, stream = read_fix_frames(path, picture)
        info['fix_frames'] = (frames, stream)
    else:
        display = rules.probe_display_frames(path, picture)
    a0 = rules.first_audio_start(path) if info['sounds'] else None
    info.update(display=display, r=rules.rate(picture.get('r_frame_rate')),
                avg=rules.rate(picture.get('avg_frame_rate')), v0=display.origin, a0=a0)
    return info


def tracks_why(info):
    if not info.get('tracks'): return []
    return ['TRACKS: ' + '; '.join(info['tracks']) + '. ffmpeg commands without -map and OpenCV may read different tracks. '
            '--fix keeps only the first moving-picture track (V:0) and the first audio track (a:0); to keep another, extract it first: '
            'ffmpeg -i <original> -map 0:V:<n> -map 0:a:<m>? -c copy one.mkv']

def judge(info):
    display = info['display']
    period = 1 / display.fps
    v0, a0, f0 = info['v0'], info.get('a0'), info['f0']
    why = tracks_why(info)
    if abs(v0) > period:
        why.append(f'START: picture starts at {float(v0):.3f}s')
    elif abs(v0 - f0) > period:
        why.append(f'START: picture starts at {float(v0):.3f}s, file at {float(f0):.3f}s')
    # An audio track exists when the track count says so; a0 is then the first decoded sample time, and a track with no readable start is a START reason.
    audio_start = 'none'
    if info.get('sounds') or a0 is not None:
        if a0 is None:
            audio_start = 'unknown'
            why.append('START: an audio track exists but the time of its first decoded sample could not be read')
        else:
            audio_start = f'{float(a0):.3f}'
            if abs(v0 - a0) > period:
                why.append(f'START: picture starts at {float(v0):.3f}s, audio at {audio_start}s')
    r, avg = info['r'], info['avg']
    # The verdict is the shared rule (vbrules.timeline_verdict, also used by cuts.py and flash.py, including the avg/r rate check);
    # the floats below are only the printed summary of the original intervals.
    why += rules.timeline_verdict(display).reasons
    if display.count == 1:
        print(f'1 frame  {float(display.fps):.3f}fps  frame intervals cannot be observed')
    else:
        pts = [float((tick - display.timestamps[0]) * display.time_base) for tick in display.timestamps]
        iv = [y - x for x, y in zip(pts, pts[1:])]
        med = st.median(iv)
        mean = st.mean(iv)
        fr = float(period)
        drift = max(abs(t - k * fr) for k, t in enumerate(pts)) / fr
        print(f'{display.count} frames  r_frame_rate {float(r or 0):.3f}  avg_frame_rate {float(avg or 0):.3f}'
              f'  pts interval median {1 / med if med > 0 else float("inf"):.3f}fps  min {min(iv) * 1000:.1f}ms max {max(iv) * 1000:.1f}ms'
              f'  grid departure {drift:.2f}fr  variation coefficient {st.pstdev(iv) / mean if mean > 0 else float("inf"):.3f}')
    print(f'start: file {float(f0):.3f}  picture {float(v0):.3f}  audio {audio_start}')
    return why


def auto_rate(display):
    # Overlapping timestamps have no usable interval for estimating a rate.
    intervals = [float((y - x) * display.time_base) for x, y in zip(display.timestamps, display.timestamps[1:]) if y > x]
    if not intervals:
        raise rules.VideoError('no positive decoded picture interval to choose a frame rate. Give it with --fps (for example --fps 25)')
    median = st.median(intervals)
    near = [d for d in intervals if abs(d - median) <= 0.0015]
    if near:
        return len(near) / sum(near)
    print(f'Picture intervals are split across several values. Choosing 1/median = {1 / median:.3f}fps. '
          'Use --fps to set a known frame rate.')
    return 1 / median


def preserve_json_values(pairs):
    # ffprobe can write the same JSON member more than once (e.g. HDR10+ MaxSCL).
    result = {}
    for key, value in pairs:
        if key in result:
            previous = result[key]
            result[key] = (*previous, value) if isinstance(previous, tuple) else (previous, value)
        else:
            result[key] = value
    return result


def selected_decoded_formats(path, display, decoder):
    # ffprobe forces a decoder for the entire video media type. For a file
    # with different video codecs, FFmpeg can select the decoder for V:0 alone.
    cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'info', '-xerror', '-nostdin', '-copyts',
           '-noautorotate', '-c:V:0', decoder, '-i', str(path), '-map', '0:V:0',
           '-vf', 'showinfo=checksum=0', '-fps_mode', 'passthrough', '-f', 'null', '-']
    result = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if result.returncode:
        raise rules.VideoError(f'could not decode {path} with {decoder}: {result.stderr.strip()[-300:]}')
    time_bases, rows = [], []
    for line in result.stderr.splitlines():
        if not line.startswith('[Parsed_showinfo_'):
            continue
        timing = re.search(r'config in time_base: (\d+/\d+)', line)
        frame = re.search(r'\bn:\s*(\d+)\s+pts:\s*(-?\d+)\s+.*?\bfmt:(\w+)', line)
        if timing:
            time_bases.append(rules.rate(timing[1]))
        if frame:
            rows.append((int(frame[1]), int(frame[2]), frame[3]))
    if (time_bases != [display.time_base] or len(rows) != display.count
            or any(index != i or pts != display.timestamps[i] for i, (index, pts, _) in enumerate(rows))):
        raise rules.VideoError(f'could not bind the {decoder} pixel formats to the decoded timestamps of {path}')
    return [fmt for _, _, fmt in rows]


def read_fix_frames(path, picture):
    """Read frame metadata through EOF and bind it to the actual decoder formats."""
    timing = rules._display_timing(path, picture)
    streams = rules.ffprobe(str(path), '-show_entries', 'stream=index,codec_type,codec_name').get('streams', [])
    codec = next((row.get('codec_name') for row in streams if row.get('index') == picture['index']), None)
    if not codec:
        raise rules.VideoError(f'could not read the codec of the selected picture track of {path}')
    decoder = DECODERS_WITH_ALPHA.get(codec)
    mixed_video = decoder and any(row.get('codec_type') == 'video' and row.get('codec_name') != codec
                                  for row in streams)
    options = ['-c:v', decoder] if decoder and not mixed_video else []
    entries = 'frame:stream=index,codec_name,pix_fmt:stream_side_data:stream_tags'
    result = subprocess.run(['ffprobe', '-v', 'error', *options, '-select_streams', 'V:0',
                             '-show_frames', '-show_entries', entries, '-of', 'json', str(path)],
                            capture_output=True, text=True, encoding='utf-8', errors='replace')
    if result.returncode or result.stderr.strip():
        decoder_name = f' with {decoder}' if options else ''
        raise rules.VideoError(f'could not decode picture metadata of {path}{decoder_name}: {result.stderr.strip()[:300]}')
    try:
        evidence = json.loads(result.stdout, object_pairs_hook=preserve_json_values)
    except ValueError as exc:
        raise rules.VideoError(f'could not read picture metadata of {path}: {exc}') from exc
    streams = evidence.get('streams', [])
    if len(streams) != 1 or streams[0].get('index') != picture['index'] or streams[0].get('codec_name') != codec:
        raise rules.VideoError(f'could not identify the decoded picture track of {path}')
    frames = evidence.get('frames') or []
    display = rules._display_from_frames(path, picture, frames, timing)
    stream = streams[0]
    if mixed_video:
        # Keep the source metadata from ffprobe, and bind each pixel format to
        # its PTS from the alpha-capable decoder used for hashing and encoding.
        formats = selected_decoded_formats(path, display, decoder)
        for frame, fmt in zip(frames, formats):
            frame['pix_fmt'] = fmt
        stream['pix_fmt'] = formats[0]
    return display, frames, stream


def check_display_transform(row, where):
    if 'rotate' in (row.get('tags') or {}):
        raise rules.VideoError(f'{where} has rotation metadata; cannot verify the display transform')
    for side in row.get('side_data_list') or []:
        name = side.get('side_data_type', '')
        identifier = re.sub(r'[^a-z0-9]', '', name.lower()) if isinstance(name, str) else ''
        if not identifier or any(term in identifier for term in DISPLAY_TRANSFORMS):
            raise rules.VideoError(f'{where} has a display transform ({name or "unknown"}); cannot verify correspondence')


def reject_hdr10_plus(info):
    frames, stream = info['fix_frames']
    if any(side.get('side_data_type') in HDR10_PLUS_TYPES
           for row in chain((stream,), frames) for side in row.get('side_data_list', [])):
        raise rules.VideoError('HDR10+ dynamic metadata is unsupported by --fix; the FFV1 copy cannot preserve it')


def check_side_data(row, where):
    for side in row.get('side_data_list', []):
        name = side.get('side_data_type')
        fields = side.keys() - {'side_data_type'}
        if name not in SIDE_DATA_EXCLUSIONS and fields not in SIDE_DATA_FIELDS.get(name, ()):
            raise rules.VideoError(f'{where}: cannot verify side data value for {name}')


def check_decoded_frames(info, role):
    """Check prerequisites for fixing or comparing the decoded frames."""
    frames, stream = info['fix_frames']
    check_display_transform(stream, f'{role} stream')
    check_side_data(stream, f'{role} stream')
    first = frames[0]
    pix_fmt = first.get('pix_fmt')
    if not first.get('width') or not first.get('height') or pix_fmt in UNREPORTED or pix_fmt != stream.get('pix_fmt'):
        raise rules.VideoError(f'could not confirm the {role} dimensions and decoded pixel format')
    for index, (row, pts) in enumerate(zip(frames, info['display'].timestamps)):
        where = f'{role} frame {index}'
        check_display_transform(row, where)
        check_side_data(row, where)
        if row.get('pts') != pts:
            raise rules.VideoError(f'could not confirm the exact PTS of {where}')
        for key in ENCODER_PROPERTIES:
            if row.get(key) != first.get(key):
                raise rules.VideoError(f'{key} changes at {where} ({first.get(key)} to {row.get(key)}); '
                                       'cannot verify correspondence')
    return frames


def comparable_frame(row):
    fields = {key: value for key, value in row.items() if key not in FRAME_EXCLUSIONS}
    fields['side_data_list'] = [side for side in row.get('side_data_list', [])
                                if side.get('side_data_type') not in SIDE_DATA_EXCLUSIONS]
    return fields


def metadata_number(value):
    if type(value) is int:
        return Decimal(value)
    if type(value) not in (str, float):
        return None
    text = str(value).strip()
    ratio = RATIO.fullmatch(text)
    try:
        if ratio:
            # Decimal converts long base-ten integers without changing Python's
            # process-wide integer-string digit limit.
            return Fraction(int(Decimal(ratio[1])), int(Decimal(ratio[2])))
        if DECIMAL_NUMBER.fullmatch(text):
            return Decimal(text)
    except (InvalidOperation, ValueError, ZeroDivisionError, OverflowError):
        pass
    return None


def mixed_number_equal(decimal, ratio):
    if not decimal or not ratio:
        return not decimal and not ratio
    # Bound the decimal exponent by the ratio's integer magnitudes before
    # Decimal compares them, so a short exponent cannot expand into a giant integer.
    limit = max(ratio.numerator.bit_length(), ratio.denominator.bit_length())
    return abs(decimal.adjusted()) <= limit and decimal == ratio


def metadata_equal(left, right):
    # Compare numeric metadata by exact value, including differently written fractions.
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(metadata_equal(left[k], right[k]) for k in left)
    if type(left) is type(right) and isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(metadata_equal(a, b) for a, b in zip(left, right))
    if type(left) is type(right) and left == right:
        return True
    a, b = metadata_number(left), metadata_number(right)
    if a is None or b is None:
        return False
    if isinstance(a, Fraction) and isinstance(b, Decimal):
        return mixed_number_equal(b, a)
    if isinstance(a, Decimal) and isinstance(b, Fraction):
        return mixed_number_equal(a, b)
    return a == b


def side_data_equal(left, right):
    def by_type(items):
        groups = {}
        for item in items:
            groups.setdefault(item['side_data_type'], []).append(item)
        return groups

    a, b = by_type(left), by_type(right)
    if a.keys() != b.keys():
        return False
    for kind, items in a.items():
        remaining = b[kind]
        if len(items) != len(remaining):
            return False
        for item in items:
            for index, candidate in enumerate(remaining):
                if metadata_equal(item, candidate):
                    remaining.pop(index)
                    break
            else:
                return False
    return True


def correspondence_plan(display, fps):
    """Map each source frame to a nonempty range of CFR slots, using exact PTS and EOF."""
    if display.count == 1:
        # The one-picture contract puts its sole frame in slot zero.
        return [range(1)]
    if any(a == b for a, b in zip(display.timestamps, display.timestamps[1:])):
        raise rules.VideoError('source frames share a PTS; cannot verify correspondence')
    if display.last_duration is None:
        raise rules.VideoError('source has no reported last display duration; cannot verify correspondence')

    # Each boundary is the nearest grid point to its exact time. A halfway
    # boundary has two equally close grids, so it cannot establish a plan.
    first = display.timestamps[0]
    scale = display.time_base * fps
    end = display.timestamps[-1] + display.last_duration
    boundaries = []
    for tick in (*display.timestamps, end):
        slot = (tick - first) * scale
        lower, remainder = divmod(slot.numerator, slot.denominator)
        if 2 * remainder == slot.denominator:
            raise rules.VideoError(f'picture boundary at PTS {tick} is halfway between CFR slots {lower} and {lower + 1}')
        boundaries.append(lower + (2 * remainder > slot.denominator))
    plan = []
    for index, (start, stop) in enumerate(zip(boundaries, boundaries[1:])):
        if start >= stop:
            raise rules.VideoError(f'the selected CFR grid would drop source frame {index}; choose another --fps')
        plan.append(range(start, stop))
    return plan


def decoded_hashes(path, display, pix_fmt, decoder=None):
    """SHA-256 per raw frame in decoder order, bound to the exact decoded timestamps."""
    options = ['-c:V:0', decoder] if decoder else []
    cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-xerror', '-nostdin', '-copyts',
           '-noautorotate', *options, '-i', str(path), '-map', '0:V:0', '-fps_mode:v', 'passthrough',
           '-enc_time_base:v', 'demux', '-c:v', 'rawvideo', '-threads:v', '1',
           '-pix_fmt', f'+{pix_fmt}', '-f', 'framehash', '-hash', 'sha256', '-']
    result = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if result.returncode or result.stderr.strip():
        raise rules.VideoError(f'could not hash decoded {pix_fmt} frames of {path}: {result.stderr.strip()[:300]}')
    lines = result.stdout.splitlines()
    rows = [line for line in lines if not line.startswith('#')]
    if len(rows) != display.count:
        raise rules.VideoError(f'{path}: decoded {display.count} frames but read {len(rows)} frame hashes')
    try:
        hash_base = next(rules.rate(line.removeprefix('#tb 0: ')) for line in lines if line.startswith('#tb 0: '))
        if '#hash: SHA256' not in lines or hash_base is None:
            raise ValueError('missing SHA-256 header or time base')
        hashes = []
        for index, (row, timestamp) in enumerate(zip(rows, display.timestamps)):
            stream, _, pts, _, size, digest = (field.strip() for field in row.split(','))
            if (stream != '0' or int(size) <= 0 or not re.fullmatch(r'[0-9a-f]{64}', digest)
                    or int(pts) * hash_base != timestamp * display.time_base):
                raise ValueError(f'hash row {index} does not describe the decoded frame')
            hashes.append(digest)
    except (StopIteration, ValueError) as exc:
        raise rules.VideoError(f'could not verify decoded frame hashes of {path}: {exc}') from exc
    return hashes


def validate_copy(copy, plan, fixed_rate, source_frames, source_hashes, path):
    why = judge(copy)
    if why:
        for reason in why:
            print(reason)
        raise rules.VideoError('see the timeline reasons above')
    copy_display = copy['display']
    count = plan[-1].stop
    if copy_display.count != count:
        raise rules.VideoError(f'expected {count} CFR frames, got {copy_display.count}')
    copy_frames = check_decoded_frames(copy, 'copy')
    check_copy_intervals(copy_display, copy_frames, fixed_rate)
    copy_hashes = decoded_hashes(path, copy_display, copy_frames[0]['pix_fmt'],
                                 DECODERS_WITH_ALPHA.get(copy['fix_frames'][1].get('codec_name')))
    for index, slots in enumerate(plan):
        check_side_data(source_frames[index], f'source frame {index}')
        source_fields = comparable_frame(source_frames[index])
        for slot in slots:
            copy_fields = comparable_frame(copy_frames[slot])
            for key in sorted(source_fields.keys() | copy_fields.keys()):
                before = source_fields.get(key, '(unreported)')
                after = copy_fields.get(key, '(unreported)')
                if key == 'side_data_list':
                    equal = side_data_equal(before, after)
                else:
                    equal = key in source_fields and key in copy_fields and metadata_equal(before, after)
                if not equal:
                    raise rules.VideoError(f'copy frame {slot}, source frame {index}: {key} changed '
                                           f'from {before!r} to {after!r}')
            if copy_hashes[slot] != source_hashes[index]:
                raise rules.VideoError(f'copy frame {slot} does not match source frame {index} on the CFR grid')


def check_copy_intervals(display, frames, fixed_rate):
    # Matroska PTS use whole ticks with positive halves rounded up. FFmpeg 9.0
    # reads DefaultDuration by truncating to whole ticks independently of PTS.
    # https://github.com/FFmpeg/FFmpeg/blob/n9.0.1/libavformat/matroskadec.c#L4365-L4370
    ticks_per_frame = 1 / (fixed_rate * display.time_base)
    num, den = ticks_per_frame.numerator, ticks_per_frame.denominator
    default = num // den

    def boundary(slot):
        return (2 * slot * num + den) // (2 * den)

    for i, (pts, frame) in enumerate(zip(display.timestamps, frames)):
        expected = boundary(i)
        if pts != expected:
            raise rules.VideoError(f'copy frame {i} has PTS {pts}, expected {expected} on the CFR grid')
        next_tick = boundary(i + 1)
        allowed = {next_tick, pts + default}
        if i + 1 == len(frames):
            duration = display.last_duration
            end = None if duration is None else pts + duration
            if end not in allowed:
                ticks = ' or '.join(map(str, sorted(allowed)))
                raise rules.VideoError(f'copy frame {i} ends at tick {end}, expected tick {ticks} on the CFR grid')
        else:
            # When duration is missing, the checked next PTS defines the interval.
            duration = frame.get('duration')
            if duration is not None and (type(duration) is not int or duration <= 0 or pts + duration not in allowed):
                raise rules.VideoError(f'copy frame {i} has display duration {duration}, '
                                       'inconsistent with the CFR grid')


def check_encoder_frames(observed, plan):
    """Read FFmpeg's decoder frame number for each actual encoder input."""
    expected_count = plan[-1].stop
    if len(observed) != expected_count:
        raise rules.VideoError(f'expected {expected_count} encoder frame observations, got {len(observed)}')
    for index, slots in enumerate(plan):
        for slot in slots:
            if observed[slot].split() != [str(slot), str(index)]:
                raise rules.VideoError(f'encoder frame {slot} expected source frame {index}, '
                                       f'FFmpeg reported {observed[slot]!r} (output and source frame numbers)')


def output_exists(out):
    return rules.VideoError(f'--fix output already exists: {out}. Choose an unused .mkv output path')


def publish_copy(temp, out):
    if os.name == 'nt':
        # Windows rename is a same-volume move that fails if the target exists.
        os.rename(temp, out)
    else:
        os.link(temp, out)


def encode_copy(cmd, temp, preserve_unknown_range):
    if not preserve_unknown_range:
        cmd += ['-f', 'matroska', str(temp)]
        print('normalising:', ' '.join(cmd), flush=True)
        result = subprocess.run(cmd, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')
        return result.returncode, result.stderr

    # FFmpeg negotiates limited range at the FFV1 encoder when input range
    # is unspecified. A stream-copy mux can clear that new container tag.
    cmd += ['-f', 'matroska', 'pipe:1']
    remux = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-xerror', '-nostdin', '-y',
             '-copyts', '-i', 'pipe:0', '-map', '0', '-c', 'copy', '-color_range', 'unknown',
             '-avoid_negative_ts', 'disabled', '-f', 'matroska', str(temp)]
    print('normalising:', ' '.join(cmd), flush=True)
    with tempfile.TemporaryFile(dir=temp.parent) as errors:
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errors) as encoder:
            try:
                result = subprocess.run(remux, stdin=encoder.stdout, stderr=subprocess.PIPE,
                                        text=True, encoding='utf-8', errors='replace')
            finally:
                encoder.stdout.close()
            status = encoder.wait()
        errors.seek(0)
        return status or result.returncode, errors.read().decode('utf-8', errors='replace') + result.stderr


@contextmanager
def defer_temp_interrupt():
    # Delay SIGINT until the acquired resource or completed move has been
    # recorded by the caller. Python delivers SIGINT in the main thread.
    if current_thread() is not main_thread():
        yield
        return
    interrupted = False

    def remember_interrupt(_signum, _frame):
        nonlocal interrupted
        interrupted = True

    previous = signal.signal(signal.SIGINT, remember_interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
    if interrupted:
        raise KeyboardInterrupt


@contextmanager
def write_verified_copy(a, info, out, fixed_rate):
    display = info['display']
    picture = info['picture']
    source_frames = check_decoded_frames(info, 'source')
    pix_fmt = source_frames[0]['pix_fmt']
    if pix_fmt.startswith('yuvj'):
        raise rules.VideoError(f'--fix cannot preserve full-range {pix_fmt}: FFV1 does not accept this decoded pixel '
                               'format. No copy was written. Keep the original')
    decoder = DECODERS_WITH_ALPHA.get(info['fix_frames'][1].get('codec_name'))
    options = ['-c:V:0', decoder] if decoder else []
    plan = correspondence_plan(display, fixed_rate)
    source_hashes = decoded_hashes(a.video, display, pix_fmt, decoder)

    tags = {key: picture[key] for key in PICTURE_TAGS
            if picture.get(key) not in (*UNREPORTED, '0', 0)}
    cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-noautorotate',
           *options, '-i', a.video, '-map', '0:V:0']
    filters = f'setpts=PTS-STARTPTS,fps={fixed_rate}'
    if display.count == 1:
        # Set the rate and retain one picture without cutting off the audio.
        filters += ':eof_action=pass,trim=end_frame=1'
        cmd += ['-fps_mode:v', 'passthrough']
    # ni is assigned by the decoder and kept on frames through the fps filter.
    # Send stats to stderr with a dedicated prefix, keeping media stdout free
    # for the Matroska pipe when we need a second mux.
    cmd += ['-vf', filters, '-c:v', 'ffv1', '-pix_fmt', f'+{pix_fmt}',
            '-stats_enc_pre:v', 'pipe:2', '-stats_enc_pre_fmt:v', FRAME_STAT_PREFIX + '{n} {ni}']
    for key, value in tags.items():
        # ffprobe reports the RGB matrix as gbr, while the encoder option accepts rgb.
        option_value = 'rgb' if key == 'color_space' and value == 'gbr' else str(value)
        cmd += [PICTURE_TAGS[key], option_value]
    off = float(info['v0'] - info['f0'])
    if info['audio']:
        cmd += ['-map', '0:a:0', '-af', f'asetpts=PTS-{off:.6f}/TB,{rules.AUDIO_TIMELINE_FILTER}', '-c:a', 'aac', '-b:a', '192k']
    fd = name = None
    try:
        with defer_temp_interrupt():
            fd, name = tempfile.mkstemp(prefix='.timecheck-', suffix='.mkv', dir=out.parent)
            os.close(fd)
            fd = None
        temp = Path(name)
        unknown_range = source_frames[0].get('color_range') in UNREPORTED
        status, output = encode_copy(cmd, temp, unknown_range)
        observed = []
        errors = []
        for line in output.splitlines():
            if line.startswith(FRAME_STAT_PREFIX):
                observed.append(line.removeprefix(FRAME_STAT_PREFIX))
            else:
                errors.append(line)
        errors = '\n'.join(errors)
        if errors:
            print(errors.rstrip(), file=sys.stderr)
        if status or errors.strip():
            raise rules.VideoError(f'ffmpeg could not make the lossless .mkv copy in source pixel format {pix_fmt}. See the FFmpeg error above')
        print('--- checking the copy again')
        try:
            copy = probe(str(temp), correspondence=True)
            validate_copy(copy, plan, fixed_rate, source_frames, source_hashes, temp)
            check_encoder_frames(observed, plan)
            expected = {key: source_frames[0][key] for key in ('width', 'height', 'pix_fmt')} | tags
            for key, value in expected.items():
                actual = copy['picture'].get(key)
                if actual != value:
                    raise rules.VideoError(f'recorded picture {key} changed from {value} to {actual}')
            if copy['pictures'] != 1 or copy['sounds'] != int(info['audio'] is not None):
                raise rules.VideoError('copy must contain the selected tracks')
            if display.count == 1 and copy['display'].fps != fixed_rate:
                raise rules.VideoError('one-frame copy must have the requested rate')
        except rules.VideoError as exc:
            raise rules.VideoError(f'the copy did not pass the check: {exc}') from exc
        yield temp, copy['display'].fps
    finally:
        try:
            if fd is not None:
                os.close(fd)
        finally:
            if name is not None:
                try:
                    Path(name).unlink(missing_ok=True)
                except OSError as exc:
                    print(f'WARNING: could not remove temporary copy {name}: {exc}', file=sys.stderr)



class Publication:
    def __init__(self):
        self.committed = False

    def interrupt(self, _signum, _frame):
        # The CLI keeps this handler installed through interpreter exit.
        if not self.committed:
            raise KeyboardInterrupt

    def publish(self, temp, out):
        staged = temp.stat()
        with defer_temp_interrupt():
            try:
                publish_copy(temp, out)
            except FileExistsError as exc:
                raise output_exists(out) from exc
            except (OSError, KeyboardInterrupt) as exc:
                # An exception after the move can still leave the verified file in place.
                try:
                    self.committed = os.path.samestat(staged, out.stat())
                except OSError:
                    pass
                if isinstance(exc, OSError):
                    raise rules.VideoError(f'could not publish {out}: {exc}') from exc
                raise
            self.committed = True


def run_check(publication):
    ap = argparse.ArgumentParser(description='Decode and validate the whole display timeline.')
    ap.add_argument('video')
    ap.add_argument('--fix', metavar='OUT', help='if needed, verify picture correspondence and publish a zero-start '
                    'FFV1 CFR copy with the selected audio. OUT must be an unused .mkv path. '
                    'HDR10+, decoded full-range yuvj formats and audio starting before the picture are unsupported. '
                    'A CFR copy can change flash candidates')
    ap.add_argument('--fps', help='CFR rate for --fix (e.g. 25 or 30000/1001). Every source frame needs a slot; the default is estimated from positive intervals')
    ap.add_argument('--crf', type=int, help='accepted for compatibility; ignored with lossless FFV1')
    a = ap.parse_args()
    if a.fix == '':
        ap.error('--fix must not be empty')
    if a.fps is not None and rules.rate(a.fps) is None:
        raise rules.VideoError('--fps must be a positive frame rate')
    if a.crf is not None:
        print('WARNING: --crf is ignored; --fix uses lossless FFV1', file=sys.stderr)
    if a.fix:
        requested = Path(a.fix)
        out = requested if requested.suffix.lower() == '.mkv' else requested.with_suffix('.mkv')
        if os.path.lexists(out):
            raise output_exists(out)
    info = probe(a.video, correspondence=bool(a.fix))
    if a.fix:
        reject_hdr10_plus(info)
    why = judge(info)
    if not why:
        print('OK: the display timeline and start offsets pass. Use this video as it is')
        if a.fix:
            print(f'Using original: {json.dumps(str(Path(a.video).absolute()))}')
        return 0
    for reason in why:
        print(reason, flush=True)
    if not a.fix:
        print('For flash analysis, first try flash.py on the original. If a copy is needed, try '
              'timecheck.py <original> --fix <new-output.mkv>; see SKILL.md.')
        return 3
    if out != requested:
        print(f'--fix writes Matroska; using {out} instead of {a.fix}', flush=True)
    if info['audio'] is not None:
        if info['a0'] is None:
            raise rules.VideoError('cannot verify the selected audio start; use the original')
        lead = info['v0'] - info['a0']
        if lead > 0:
            raise rules.VideoError(f'selected audio starts {float(lead):.3f} s before picture. '
                                   'A zero-start copy would cut this audio; use the original')
    display = info['display']
    if a.fps is not None:
        fixed_rate = rules.rate(a.fps)
        if fixed_rate is None:
            raise rules.VideoError('--fps must be a positive frame rate')
    else:
        estimate = auto_rate(display)
        common = tuple(map(rules.rational, ('24000/1001', 24, 25, '30000/1001', 30, 48, 50, '60000/1001', 60)))
        fixed_rate = min(common, key=lambda r: abs(estimate - r))
        if abs(estimate / fixed_rate - 1) > 0.01:
            fixed_rate = rules.rational(f'{estimate:.3f}')
    with write_verified_copy(a, info, out, fixed_rate) as (temp, recorded_rate):
        sys.stdout.flush()
        publication.publish(temp, out)
    print(f'copy {out}: {recorded_rate}fps constant, first picture frame = 0 s.', flush=True)
    print('WARNING: CFR grid rounding can move frame boundaries and can add or remove flash candidates. '
          'Flash times and duration limits use the analysed file. Consult the original PTS for original timing.',
          flush=True)
    print('OK: the copy passes. Read the frame cadence evidence together with the original picture intervals.',
          flush=True)
    print(f'Created copy: {json.dumps(str(out.absolute()))}', flush=True)
    return 0


def discard_closed_stdout():
    # A closed Windows pipe can report EINVAL. Redirect its descriptor so a
    # second flush at interpreter shutdown cannot turn the exit code into 120.
    try:
        with open(os.devnull, 'wb') as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
    except (OSError, ValueError):
        sys.stdout = None


def main(publication=None):
    if publication is None:
        publication = Publication()
    try:
        status = run_check(publication)
        sys.stdout.flush()
        return status
    except (rules.VideoError, OSError, ValueError, KeyboardInterrupt) as exc:
        if __name__ == '__main__':
            if isinstance(exc, OSError):
                discard_closed_stdout()
            else:
                try:
                    sys.stdout.flush()
                except OSError:
                    discard_closed_stdout()
        if publication.committed:
            return 0
        die('timecheck interrupted' if isinstance(exc, KeyboardInterrupt) else str(exc))


if __name__ == '__main__':
    publication = Publication()
    signal.signal(signal.SIGINT, publication.interrupt)
    exit_code = main(publication)
    sys.exit(exit_code)
