# video-breakdown core

Check a video's display timeline and find short brightness flashes. Use videos you have the right to study. [한국어](README.ko.md)

Cut classification, reuse, effects analysis and the remaining commands are planned for the next release.

A music video made with the broader workflow: https://www.youtube.com/watch?v=KB780YjHOww

## Requirements and installation

- The verified Windows installation baseline is Python 3.14.5, FFmpeg 9.0.1 and ffprobe 9.0.1 on PATH. Earlier versions are unverified.
- The commands use the Python standard library. Keep `scripts/vbrules.py` beside them. Normalization needs the FFV1 and AAC encoders. VP8 and VP9 sources also need the libvpx and libvpx-vp9 decoders.
- The test runner uses Windows PowerShell 5.1, Pillow and FFmpeg builds with libx264, libx265, libvpx, libvpx-vp9, libaom-av1 and prores_ks encoders. The commands themselves do not require PowerShell or Pillow.

For Claude Code, copy `SKILL.md` and the entire `scripts` folder into a new `video-breakdown-core` folder under your user-level `.claude/skills` or project-level `.claude/skills`. Copy the READMEs and LICENSE alongside them. When updating an existing installation, removed files can remain; check the destination. The scripts can also be run directly from this folder. No Python packages are required for the commands.

## Usage

In PowerShell, set `$py` to your Python executable, `$sk` to this package's `scripts` directory, and `$video` to the video path. Use `-I` to isolate imports and `-X utf8` for Unicode output.

```powershell
$py = 'python'
$sk = '.\scripts'
$video = '<path-to-video>'
& $py -I -B -X utf8 "$sk\flash.py" . --video "$video"
$flashExit = $LASTEXITCODE
if ($flashExit -eq 2) { throw 'Flash argument or measurement error; inspect the message' }
if ($flashExit -ne 0 -and $flashExit -ne 1) { throw "Flash exited $flashExit" }
if ($flashExit -eq 1) {
    & $py -I -B -X utf8 "$sk\timecheck.py" "$video"
    $timelineExit = $LASTEXITCODE
    if ($timelineExit -eq 3) {
        $output = '<new-unused-output.mkv>'
        $fixLines = @(& $py -I -B -X utf8 "$sk\timecheck.py" "$video" --fix "$output")
        $fixExit = $LASTEXITCODE
        $fixLines | ForEach-Object { Write-Output $_ }
        if ($fixExit -eq 2) { Write-Output 'Normalization unavailable; retain the original and see Known limits' }
        elseif ($fixExit -ne 0) { throw "Normalization failed ($fixExit)" }
        else {
            $paths = @($fixLines | Where-Object { $_ -match '^(Created copy:|Using original:) ' })
            if ($paths.Count -ne 1) { throw 'Expected one selected path' }
            $selected = ConvertFrom-Json -InputObject ($paths[0] -replace '^(Created copy:|Using original:) ', '')
            & $py -I -B -X utf8 "$sk\flash.py" . --video "$selected"
            if ($LASTEXITCODE -ne 0) { throw "Flash on selected video failed ($LASTEXITCODE)" }
        }
    } elseif ($timelineExit -ne 0) { throw "Timeline check failed ($timelineExit); inspect the message" }
    else { Write-Output 'Retain the original; inspect the flash input error and Known limits' }
}
```

`timecheck.py` diagnoses the first moving-picture track and checks track layout, the absolute picture start, and the picture start relative to the file and first decoded audio sample. It returns 0 when the input or copy passes, 3 when normalization is needed and no fix was requested, and 2 on a read or fix error. For flash analysis, run `flash.py` on the preserved original first. If its input check fails, or a normalized timeline is otherwise needed, inspect the reason; on timecheck exit 3, choose a new, unused path and run `timecheck.py <original> --fix <new-output.mkv>`. Add `--fps 25` or `--fps 30000/1001` if the rate is known. The command validates a zero-start CFR FFV1 copy before saving it and refuses any existing destination. Use the path on the `Created copy:` line as `--video`. If the input already passes, `--fix` leaves it as is and prints `Using original:`. Both lines give the absolute path as an ASCII-escaped JSON string. In Windows PowerShell 5.1, pass the text following the label to `ConvertFrom-Json` to recover the path, including on a CP949 console.

`flash.py <workdir> --video <video>` reports candidate times relative to the first displayed frame and candidate lengths in frames. Without `--video`, it reads `<workdir>/src.mp4`. The default `--rise` is 12 and the brightness rise must exceed it. Supply a finite, nonnegative value. The default `--flash-max` is 0.13 seconds. Supply a finite, positive value. The cap uses the selected video's display time from the first bright frame to the next darker frame.

`flash.py` returns 0 after analysis or when it skips a clip with fewer than four decoded frames. Exit 1 covers input checks such as track layout, picture start relative to file start, and display timeline. Exit 2 covers invalid arguments, a picture track with no decoded frames, and failed brightness measurements. A nonzero absolute start or an audio start offset can require normalization in `timecheck.py` while `flash.py` can still analyse the picture timeline.

## Known limits

- Brightness rises are compared using FFmpeg's rounded YAVG measurements; near the threshold, an exact rise of 12 can be reported as exceeding it, or a slightly larger rise can be missed.

- Multiple audio tracks can block original flash analysis; for full-range `yuvj` where `--fix` also fails, remux the first picture and audio without re-encoding (`ffmpeg -i input.mkv -map 0:V:0 -map 0:a:0 -c copy output.mkv`) and run `flash.py` on that copy; other timeline checks may still reject it.
- A single-frame input needing normalization requires an explicit `--fps` rate.

- The bundled runner does not specifically exercise empty decoded video or altered brightness measurement rows.

- An already-passing HDR10+ source is still rejected by `--fix`; run without `--fix` and use the original.
- Temporary brightness measurement file I/O errors can produce a traceback and exit 1.
- Duplicate PTS or a missing last display duration can prevent `--fix` from verifying correspondence, even when the check suggests it.

- Timeline checks decode the full display timeline. Normalization also needs temporary disk space, a lossless encode and full decoded picture checks. The copy can repeat frames. CFR grid rounding can move frame boundaries and add or remove flash candidates near the duration cap. Use the original PTS for original timing and cadence.
- `--fix` keeps the first moving-picture track and first audio track. Pixel verification applies to the video. Audio is re-encoded as AAC at 192 kb/s and may be padded with silence. If the first selected audio sample is earlier than the first picture, or its start cannot be verified, `--fix` stops before encoding. It also rejects HDR10+ and stops if it cannot verify picture correspondence, frame metadata, display transforms or the timeline.
- If normalization is needed and a source decodes to a legacy full-range `yuvj` format, including some H.264 and HEVC clips, `--fix` exits 2 before encoding because FFV1 cannot take that exact format. Keep the original.
- Flash candidates can start from the third frame and need a following darker frame. The baseline uses the preceding frame and, when available, the nearest earlier frame outside detected flashes from frame three onward. Inspect the first two frames directly for flashes at the start.
- Normalizing a single still frame can shorten its display to one frame interval.
- Use an output folder you control. A process that can modify the staged file can interfere with verification and publication.
- Flash detection measures luma without considering transparency. Fully transparent pixels can produce candidates.
- Flashes are candidates, not classifications: cuts, lightning and text inversions may be detected. Inspect each candidate and the two preceding and two following frames; a 4 fps sheet can miss a one-frame flash.

## Tests

Run `tests/run_all.ps1` on a writable volume that supports hard links, with `VB_PYTHON` set to a Python whose isolated mode can import Pillow (for example, installed in a virtual environment). Verify with `& $env:VB_PYTHON -I -c "from PIL import Image, ImageCms"`. The runner changes the calling PowerShell session’s console output encoding to UTF-8. The selected original regression files contain additional cases for the broader project, but the runner selects only core cases; the real-file tests use generated clips. The last line is `ALL PASS` (exit 0) or `FAILED n` (exit 1).

## License

MIT. See [LICENSE](LICENSE).
Instagram: [@gyulbit.music](https://www.instagram.com/gyulbit.music/) · X: [@gyulbit_music](https://x.com/gyulbit_music) · YouTube: [@gyulbit_music](https://www.youtube.com/@gyulbit_music)
