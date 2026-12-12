# video-breakdown 핵심판

영상의 표시 시간축을 확인하고 짧은 밝기 변화 후보를 찾습니다. 분석할 권리가 있는 영상을 사용하세요. [English](README.md)

컷 분류, 재사용, 효과 분석 등 나머지 명령은 다음 판에서 공개할 예정입니다.

더 넓은 작업 흐름을 활용해 만든 뮤직비디오: https://www.youtube.com/watch?v=KB780YjHOww

## 설치와 필요 환경

- Windows에서 검증한 설치 기준은 Python 3.14.5, PATH에서 실행할 수 있는 FFmpeg 9.0.1과 ffprobe 9.0.1입니다. 이전 버전은 검증 범위 밖입니다.
- 두 명령은 Python 표준 라이브러리를 사용합니다. `scripts/vbrules.py`를 두 명령과 같은 폴더에 둡니다. 정규화에는 FFV1과 AAC 인코더가 필요하며 VP8, VP9 입력에는 각각 libvpx, libvpx-vp9 디코더도 필요합니다.
- 시험 실행기에는 Windows PowerShell 5.1, Pillow, 그리고 libx264, libx265, libvpx, libvpx-vp9, libaom-av1, prores_ks 인코더가 포함된 FFmpeg가 필요합니다. 명령 자체에는 PowerShell이나 Pillow가 필요하지 않습니다.

Claude Code에서 사용하려면 사용자 또는 프로젝트의 `.claude/skills` 아래 새 `video-breakdown-core` 폴더에 `SKILL.md`와 `scripts` 폴더 전체를 복사하세요. README와 LICENSE도 함께 두세요. 기존 설치를 갱신할 때 배포본에서 빠진 파일은 남을 수 있으니 확인하세요. 이 폴더에서 스크립트를 직접 실행해도 됩니다.

## 사용법

PowerShell에서 Python 실행 파일, 이 패키지의 `scripts` 경로, 영상 경로를 지정합니다. `-I`는 import 환경을 분리하고 `-X utf8`은 유니코드 출력을 위한 옵션입니다.

```powershell
$py = 'python'
$sk = '.\scripts'
$video = '<영상 경로>'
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

`timecheck.py`는 첫 동영상 트랙의 시간축과 트랙 구성, 화면의 절대 시작 시각, 파일 및 첫 디코딩 오디오 샘플에 대한 화면 시작 차이를 검사합니다. 종료 코드 0은 원본 또는 복사본 통과, 3은 정규화가 필요하지만 요청하지 않은 경우, 2는 읽기 또는 정규화 오류입니다. 플래시 분석은 보존한 원본에 `flash.py`를 먼저 실행하세요. 원본의 입력 검사가 실패하거나 정규화 시간축이 필요하면 이유를 확인하고, 시간축 검사 종료 3에서 비어 있는 새 이름을 골라 `timecheck.py <원본> --fix <새출력.mkv>`를 실행하세요. 프레임 레이트를 알면 `--fps 25` 또는 `--fps 30000/1001`처럼 지정할 수 있습니다. 0초 시작 CFR FFV1 복사본을 검증한 뒤 저장하며 이미 있는 경로는 거부합니다. `Created copy:`에 표시된 경로를 `--video`에 사용하세요. 원본이 이미 통과하면 `--fix`는 원본을 사용하도록 `Using original:`을 출력합니다. 두 줄의 절대 경로는 ASCII로 이스케이프한 JSON 문자열입니다. Windows PowerShell 5.1에서는 표지 뒤의 문자열을 `ConvertFrom-Json`에 넘기면 CP949 콘솔에서도 한글 경로를 복원할 수 있습니다.

`flash.py <작업폴더> --video <영상>`은 첫 표시 프레임을 기준으로 후보 시각과 프레임 수를 출력합니다. `--video`를 생략하면 `<작업폴더>/src.mp4`를 읽습니다. 밝기 상승 폭은 `--rise`를 넘어야 합니다. 기본값은 12이며 0 이상인 유한한 수를 받습니다. `--flash-max`는 기본값 0.13초이며 양의 유한한 수를 받습니다. 상한은 선택한 영상에서 첫 밝은 프레임부터 이어지는 첫 어두운 프레임까지의 실제 표시 시간에 적용합니다.

`flash.py`의 종료 코드 0은 분석 완료 또는 디코딩한 프레임이 네 개 미만이라 검사를 건너뛴 경우입니다. 1은 트랙 구성, 파일 시작에 대한 화면 시작 차이, 표시 시간축 등 입력 검사에서 중단한 경우입니다. 2는 잘못된 인자, 디코딩된 화면 없음 또는 밝기 측정 실패입니다. 화면의 절대 시작이나 오디오 시작 차이 때문에 `timecheck.py`가 정규화를 요구하더라도 `flash.py`는 영상 표시 시간축을 분석할 수 있습니다.

## 알려진 제한

- 밝기 상승은 FFmpeg가 반올림해 출력한 YAVG 측정값으로 비교하므로 임계값 근처에서 정확히 12인 상승이 초과로 표시되거나 그보다 조금 큰 상승이 빠질 수 있습니다.

- 오디오가 여러 트랙이면 원본 플래시 분석이 막힐 수 있습니다. `yuvj` 때문에 `--fix`도 실패하면 첫 화면과 오디오를 재인코딩 없이 복사한 뒤 (`ffmpeg -i input.mkv -map 0:V:0 -map 0:a:0 -c copy output.mkv`) 그 복사본에 `flash.py`를 실행하세요. 다른 시간축 조건은 여전히 실패할 수 있습니다.
- 정규화가 필요한 한 프레임 입력은 `--fps`를 명시해야 합니다.

- 동봉 실행기는 디코딩 프레임이 없는 영상과 변조된 밝기 측정 행을 별도 시험하지 않습니다.

- 이미 통과한 HDR10+ 원본도 `--fix`에서는 거부됩니다. `--fix` 없이 확인하고 원본을 사용하세요.
- 밝기 측정 임시 파일 입출력 오류는 traceback과 종료 코드 1을 낼 수 있습니다.
- PTS 중복이나 마지막 표시 길이 누락 시 검사가 정규화를 권해도 `--fix`가 대응을 검증하지 못할 수 있습니다.

- 시간축 검사는 전체 표시 시간축을 디코딩합니다. 정규화에는 임시 디스크 공간, 무손실 인코딩과 전체 디코딩 영상 검증이 추가로 필요합니다. 복사본에는 반복 프레임이 생길 수 있습니다. CFR 격자 반올림으로 프레임 경계가 옮겨지면 길이 상한 근처의 후보가 추가되거나 빠질 수 있습니다. 원본 시각과 프레임 간격은 원본 PTS에서 확인하세요.
- `--fix`는 첫 동영상과 첫 오디오 트랙을 사용합니다. 무손실 검증 범위는 영상 픽셀입니다. 오디오는 AAC 192 kb/s로 다시 인코딩하며 무음이 채워질 수 있습니다. 선택한 오디오가 첫 화면보다 먼저 시작하거나 시작을 확인할 수 없으면 인코딩 전에 중단합니다. HDR10+가 있거나 화면 대응, 프레임 메타데이터, 표시 변환, 시간축을 검증할 수 없을 때도 중단합니다.
- 정규화가 필요한 영상이 일부 H.264·HEVC처럼 전체 범위 `yuvj` 형식으로 디코딩되면 FFV1이 그 형식을 그대로 받지 못해 `--fix`가 인코딩 전 종료 코드 2로 중단합니다. 원본을 보관하세요.
- 플래시 후보는 세 번째 프레임부터 시작할 수 있으며 뒤에 어두운 프레임이 필요합니다. 밝기 기준에는 직전 프레임과 세 번째 프레임 이후에 있는 가장 가까운 플래시 바깥 프레임을 사용합니다. 맨 앞의 플래시는 첫 두 프레임을 직접 확인하세요.
- 정지 화면 한 장으로 된 영상을 정규화하면 표시 시간이 한 프레임 간격으로 줄어들 수 있습니다.
- 쓰기 권한을 관리하는 출력 폴더를 사용하세요. 임시 파일을 수정할 수 있는 다른 프로세스는 검증과 게시에 영향을 줄 수 있습니다.
- 플래시 측정은 투명도를 고려하지 않으므로 완전히 투명한 픽셀에서도 후보가 나올 수 있습니다.
- 검출 결과는 분류가 아닌 후보입니다. 컷, 번개, 글자 반전도 잡힐 수 있습니다. 각 후보와 앞뒤 두 프레임을 확인하세요. 4 fps 시트는 한 프레임 플래시를 놓칠 수 있습니다.

## 시험

쓰기 가능하고 하드 링크를 지원하는 볼륨에서 격리 모드로 Pillow를 불러올 수 있는 Python(예: 가상환경)을 `VB_PYTHON`에 지정하고 `tests/run_all.ps1`을 실행하세요. `& $env:VB_PYTHON -I -c "from PIL import Image, ImageCms"`로 확인할 수 있습니다. 실행기는 호출한 PowerShell 세션의 콘솔 출력 인코딩을 UTF-8로 바꿉니다. 선택된 원본 회귀 시험 파일에는 다른 명령의 사례도 있지만 실행기는 핵심 사례만 선택합니다. 실제 파일 시험에는 생성 영상을 씁니다. 마지막 줄이 `ALL PASS`면 종료 0, `FAILED n`이면 종료 1입니다.

## 라이선스

MIT. [LICENSE](LICENSE)를 참고하세요.
인스타그램: [@gyulbit.music](https://www.instagram.com/gyulbit.music/) · X: [@gyulbit_music](https://x.com/gyulbit_music) · 유튜브: [@gyulbit_music](https://www.youtube.com/@gyulbit_music)
