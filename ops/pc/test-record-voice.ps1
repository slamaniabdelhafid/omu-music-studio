<#
  Tests for record-voice.ps1 (D-181), with synthetic files only (never the microphone):
    powershell -ExecutionPolicy Bypass -File .\ops\pc\test-record-voice.ps1
  Makes takes with ffmpeg in a temporary folder (2 s of "room" noise, then a "voice" tone), checks
  the level report and verdict, compares the numbers with the voice checker's (apps/api, if uv
  works), checks the limits still match voice_dataset.py, the microphone choice, and that a file
  is never overwritten. Deletes its temporary folder at the end.
#>
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:OMU_RECORD_VOICE_LIB = "1"
. (Join-Path $here "record-voice.ps1")
$env:OMU_RECORD_VOICE_LIB = $null

$fails = 0
function Check([bool] $ok, [string] $what) {
  if ($ok) { Write-Host "  ok    $what" } else { Write-Host "  FAIL  $what"; $script:fails++ }
}

$tmp = Join-Path ([IO.Path]::GetTempPath()) ("omu-rec-test-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory $tmp | Out-Null
$ff = Get-Ffmpeg

function New-Take([string] $name, [double] $toneDb, [double] $noiseDb, [double] $seconds = 6) {
  # A sine at $toneDb peak (RMS 3 dB lower) after 2 s of white noise at $noiseDb RMS, plus the noise under the tone.
  $path = Join-Path $tmp "$name.wav"
  $a = [math]::Pow(10, $toneDb / 20).ToString([Globalization.CultureInfo]::InvariantCulture)
  $n = ([math]::Pow(10, $noiseDb / 20) * [math]::Sqrt(3)).ToString([Globalization.CultureInfo]::InvariantCulture)
  $expr = "$n*(2*random(0)-1)+if(gte(t,2),$a*sin(2*PI*220*t),0)"
  & $ff -hide_banner -loglevel error -f lavfi -i "aevalsrc='$expr':s=48000:d=$seconds" -ac 1 -c:a pcm_s24le $path
  return $path
}

try {
  Write-Host "Level report and verdict"
  $cases = @(
    @{ Name = "sing_xx_00"; Tone = -8; Noise = -70; Want = "good" },
    @{ Name = "sing_xx_01"; Tone = -36; Noise = -80; Want = "too quiet" },
    @{ Name = "sing_xx_02"; Tone = -0.2; Noise = -70; Want = "too loud" },
    @{ Name = "sing_xx_03"; Tone = -12; Noise = -42; Want = "too noisy" },
    @{ Name = "sing_xx_04"; Tone = -12; Noise = -52; Want = "usable" },
    @{ Name = "sing_xx_06"; Tone = -26; Noise = -75; Want = "a bit quiet" },
    @{ Name = "sing_xx_07"; Tone = -2; Noise = -70; Want = "a bit loud" }
  )
  $made = @()
  foreach ($c in $cases) {
    $p = New-Take $c.Name $c.Tone $c.Noise
    $m = Measure-Take $p
    $v = Get-Verdict $m "sing"
    Check ($v.Verdict -eq $c.Want) "$($c.Name): tone $($c.Tone), room $($c.Noise) -> '$($v.Verdict)' (want '$($c.Want)'; peak $($m.PeakDb), loud $($m.LoudDb), room $($m.NoiseDb), gap $($m.SnrDb))"
    Check ([math]::Abs($m.PeakDb - $c.Tone) -lt 0.6) "$($c.Name): peak $($m.PeakDb) near $($c.Tone)"
    $made += [pscustomobject]@{ Path = $p; M = $m }
  }
  # No pause: the tone from the first moment.
  $p = Join-Path $tmp "sing_xx_05.wav"
  & $ff -hide_banner -loglevel error -f lavfi -i "sine=f=220:d=5:sample_rate=48000" -ac 1 -c:a pcm_s24le $p
  $v = Get-Verdict (Measure-Take $p) "sing"
  Check ($v.Verdict -eq "check" -and ($v.Todo -join " ") -match "silent for the first 2 seconds") "no pause -> 'check' and says to stay silent first"
  $r = New-Take "room_xx_01" -90 -42 4
  Check ((Get-Verdict (Measure-Take $r) "room").Verdict -eq "too noisy") "room file at -42 dBFS -> 'too noisy'"
  $r = New-Take "room_xx_03" -90 -50 4
  Check ((Get-Verdict (Measure-Take $r) "room").Verdict -eq "usable") "room file at -50 dBFS -> 'usable'"
  $r = New-Take "room_xx_02" -90 -66 4
  Check ((Get-Verdict (Measure-Take $r) "room").Verdict -eq "good") "room file at -66 dBFS -> 'good'"

  Write-Host "Same numbers as the voice checker"
  $api = Join-Path $here "..\..\apps\api"
  $py = @"
import sys, json
from pathlib import Path
from omu.voice_dataset import check_file
for p in sys.argv[1:]:
    r = check_file(Path(p))
    print(json.dumps([r.peak_dbfs, r.loud_rms_dbfs, r.noise_floor_dbfs]))
"@
  $pyFile = Join-Path $tmp "cmp.py"
  Set-Content -Encoding utf8 $pyFile $py
  Push-Location $api
  $old = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  $out = & python -m uv run --no-sync python $pyFile @($made | ForEach-Object { $_.Path }) 2>$null
  $ErrorActionPreference = $old
  Pop-Location
  if ($LASTEXITCODE -ne 0 -or -not $out) {
    Write-Host "  skip  the voice checker couldn't run here (needs work/voice's apps/api and uv)"
  } else {
    $i = 0
    foreach ($line in @($out)) {
      $c = $line | ConvertFrom-Json
      $m = $made[$i].M
      $d = [math]::Max([math]::Abs($c[0] - $m.PeakDb), [math]::Max([math]::Abs($c[1] - $m.LoudDb), [math]::Abs($c[2] - $m.NoiseDb)))
      Check ($d -le 0.5) "$(Split-Path $made[$i].Path -Leaf): checker $($c -join ' / ') vs script $($m.PeakDb) / $($m.LoudDb) / $($m.NoiseDb) (within 0.5 dB)"
      $i++
    }
  }

  Write-Host "Limits match voice_dataset.py"
  $src = Get-Content -Raw (Join-Path $api "src\omu\voice_dataset.py")
  foreach ($k in "NOISE_FAIL_DBFS", "NOISE_WARN_DBFS", "SNR_FAIL_DB", "SNR_WARN_DB", "QUIET_DBFS", "HOT_PEAK_DBFS") {
    $mine = (Get-Variable $k).Value
    $ok = $src -match "(?m)^$k = (-?[0-9.]+)" -and [double]$Matches[1] -eq $mine
    Check $ok "$k = $mine"
  }

  Write-Host "Microphone choice"
  $mics = @(
    [pscustomobject]@{ Name = "Набор микрофонов (Realtek Audio)"; Id = "@device_cm_x\wave_realtek" },
    [pscustomobject]@{ Name = "Микрофон (AB13X USB Audio)"; Id = "@device_cm_x\wave_ab13x" }
  )
  Check ((Select-Mic $mics "AB13X").Id -eq "@device_cm_x\wave_ab13x") "AB13X picked by name, recorded by its ID"
  $refused = $false
  try { Select-Mic $mics "Realtek" | Out-Null } catch { $refused = "$_" -match "never used" }
  Check $refused "the Realtek array is refused even when asked for"
  $missing = $false
  try { Select-Mic @($mics[0]) "AB13X" | Out-Null } catch { $missing = "$_" -match "Plug in the AB13X" }
  Check $missing "no AB13X plugged in: a clear message, not the laptop microphone"
  $arr = @([pscustomobject]@{ Name = "Массив микрофонов (Intel Smart Sound)"; Id = "x" }, $mics[1])
  Check ((Select-Mic $arr "микрофон").Id -eq "@device_cm_x\wave_ab13x") "a Russian-named array is never picked"

  Write-Host "Names and never overwriting"
  $ErrorActionPreference = "Continue" # the script's refusals arrive on stderr
  $script = Join-Path $here "record-voice.ps1"
  $existing = Join-Path $tmp "sing_xx_00.wav"
  $before = (Get-FileHash $existing).Hash
  $o = & powershell -NoProfile -ExecutionPolicy Bypass -File $script sing_xx_00 -Folder $tmp -DryRun 2>&1 | Out-String
  Check ($o -match "never overwritten" -and (Get-FileHash $existing).Hash -eq $before) "an existing file is refused and left unchanged"
  $o = & powershell -NoProfile -ExecutionPolicy Bypass -File $script "Sing XX 00" -Folder $tmp -DryRun 2>&1 | Out-String
  Check ($o -match "isn't a dataset name") "a bad name is refused"
  $o = & powershell -NoProfile -ExecutionPolicy Bypass -File $script speak_dz_01 -Folder $tmp -DryRun 2>&1 | Out-String
  if ($o -match "Would run") {
    Check ($o -match " -n " -and $o -match "-ar 48000" -and $o -match "pcm_s24le" -and $o -match "-ac 1" -and $o -notmatch "Realtek") "dry run on this PC: the AB13X, -n, 48 kHz mono 24-bit"
  } else {
    Write-Host "  skip  the AB13X isn't plugged in now: $($o.Trim().Split("`n")[0])"
  }
  Check (-not (Test-Path (Join-Path $tmp "speak_dz_01.wav"))) "a dry run records nothing"
} finally {
  Remove-Item -Recurse -Force $tmp
}
Write-Host ""
if ($fails) { Write-Host "$fails FAILED"; exit 1 } else { Write-Host "all passed" }
