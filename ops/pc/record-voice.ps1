<#
.SYNOPSIS
  Record one voice-dataset file from the AB13X USB microphone and print a level report (D-181).

.DESCRIPTION
  Runs on the owner's PC only. Uses ffmpeg (installed by winget) for the recording and for the
  report; uploads nothing, commits nothing (.\data\ is git-ignored).

  - Finds the microphone by name (default: AB13X) and records through its ID; refuses the laptop's
    Realtek microphone array and any device named "array".
  - Refuses a bad file name and never overwrites a file (checks first, and ffmpeg runs with -n).
  - Counts down 3 seconds, then records until you press q; 48 kHz, mono, 24-bit WAV.
  - Then prints peak, loud-part level, room level, singing above the room, and a verdict, with the
    voice checker's limits (apps/api/src/omu/voice_dataset.py on work/voice).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\ops\pc\record-voice.ps1 sing_xx_00

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\ops\pc\record-voice.ps1 -Analyze .\data\voice\raw2\sing_xx_00.wav
#>
param(
  [Parameter(Position = 0)] [string] $Name,
  [string] $Folder = (Join-Path $PSScriptRoot "..\..\data\voice\raw2"),
  [string] $Device = "AB13X",
  [string] $Analyze,
  [switch] $DryRun
)

# The voice checker's limits (voice_dataset.py; test-record-voice.ps1 checks they still match).
$QUIET_DBFS = -30.0       # loud parts quieter than this: too quiet
$TARGET_LOUD_DBFS = -20.0 # where normal singing should sit
$TARGET_PEAK_DBFS = -6.0  # where the loudest notes should peak
$HOT_PEAK_DBFS = -1.0     # never above
$NOISE_FAIL_DBFS = -45.0
$NOISE_WARN_DBFS = -55.0
$SNR_FAIL_DB = 35.0
$SNR_WARN_DB = 40.0
$FRAME_SAMPLES = 960      # 20 ms at 48 kHz, as the checker's FRAME_S
$REFUSED_MIC = 'Realtek|array|Набор микрофонов|Массив микрофонов' # laptop arrays process the sound
$NAME_RE = '^[a-z]+_[a-z]{2}_\d{2}$'  # as the checker's NAME_RE

function Get-Ffmpeg {
  $cmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
  if (-not $cmd) { throw "ffmpeg wasn't found. It was installed with winget; open a new PowerShell window and try again." }
  return $cmd.Source
}

function Get-Percentile([double[]] $sorted, [double] $p) {
  # Linear, as numpy.percentile.
  if ($sorted.Count -eq 0) { return -200.0 }
  $pos = ($sorted.Count - 1) * $p / 100.0
  $lo = [math]::Floor($pos)
  $hi = [math]::Ceiling($pos)
  return $sorted[$lo] + ($sorted[$hi] - $sorted[$lo]) * ($pos - $lo)
}

function Measure-Take([string] $path) {
  <# Peak, loud (90th percentile of 20 ms frame RMS), noise (5th), as the voice checker. #>
  $ff = Get-Ffmpeg
  $filter = "aresample=48000,aformat=channel_layouts=mono,asetnsamples=n=$($FRAME_SAMPLES):p=0,astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=RMS_level+Peak_level,ametadata=print:file=-"
  $old = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  $lines = & $ff -hide_banner -nostats -loglevel error -i $path -af $filter -f null - 2>$null
  $ErrorActionPreference = $old
  $rms = New-Object System.Collections.Generic.List[double]
  $peak = -200.0
  foreach ($l in $lines) {
    $s = "$l"
    if ($s -match 'Overall\.RMS_level=(.+)$') {
      $v = $Matches[1]
      $rms.Add($(if ($v -match 'inf') { -200.0 } else { [double]::Parse($v, [Globalization.CultureInfo]::InvariantCulture) }))
    } elseif ($s -match 'Overall\.Peak_level=(.+)$') {
      $v = $Matches[1]
      if ($v -notmatch 'inf') { $peak = [math]::Max($peak, [double]::Parse($v, [Globalization.CultureInfo]::InvariantCulture)) }
    }
  }
  if ($rms.Count -eq 0) { throw "ffmpeg couldn't read $path" }
  # A partial last frame isn't a frame (the checker drops it too).
  $sorted = [double[]]($rms | Sort-Object)
  $loud = Get-Percentile $sorted 90
  $noise = Get-Percentile $sorted 5
  return [pscustomobject]@{
    Seconds = [math]::Round($rms.Count * $FRAME_SAMPLES / 48000.0, 1)
    PeakDb  = [math]::Round($peak, 1)
    LoudDb  = [math]::Round($loud, 1)
    NoiseDb = [math]::Round($noise, 1)
    SnrDb   = [math]::Round($loud - $noise, 1)
    HasPause = ($noise -lt $loud - 20)
  }
}

function Get-Verdict($m, [string] $kind) {
  <# One verdict and what to do, in the checker's order of importance. #>
  $todo = New-Object System.Collections.Generic.List[string]
  $verdict = "good"
  if ($m.PeakDb -gt $HOT_PEAK_DBFS) {
    $verdict = "too loud"
    $todo.Add("Too loud: peaks at $($m.PeakDb) dBFS (never above $HOT_PEAK_DBFS). Lower the mic level a little and record again.")
  }
  if ($kind -ne "room" -and $m.LoudDb -lt $QUIET_DBFS) {
    $verdict = "too quiet"
    $todo.Add("Too quiet: the singing sits at $($m.LoudDb) dBFS (aim for about $TARGET_LOUD_DBFS). Raise the mic level, or come closer (15-20 cm), and record again.")
  }
  if ($kind -ne "room" -and -not $m.HasPause) {
    if ($verdict -eq "good") { $verdict = "check" }
    $todo.Add("No quiet moment found, so the room wasn't measured: stay silent for the first 2 seconds after the countdown.")
  } elseif ($kind -ne "room") {
    if ($m.NoiseDb -gt $NOISE_FAIL_DBFS -or $m.SnrDb -lt $SNR_FAIL_DB) {
      if ($verdict -eq "good") { $verdict = "too noisy" }
      $todo.Add("Too noisy: the singing is only $($m.SnrDb) dB above the room (at least $SNR_WARN_DB wanted). Come closer to the microphone and make sure the fan is off. Raising the level alone raises the room too.")
    } elseif ($m.NoiseDb -gt $NOISE_WARN_DBFS -or $m.SnrDb -lt $SNR_WARN_DB) {
      if ($verdict -eq "good") { $verdict = "usable" }
      $todo.Add("Usable, but the singing is only $($m.SnrDb) dB above the room ($SNR_WARN_DB or more is better): come a little closer, or find a quieter moment.")
    }
  }
  if ($kind -eq "room" -and $m.NoiseDb -gt $NOISE_WARN_DBFS) {
    $verdict = $(if ($m.NoiseDb -gt $NOISE_FAIL_DBFS) { "too noisy" } else { "usable" })
    $todo.Add("The room is at $($m.NoiseDb) dBFS (-60 or quieter is the goal): turn off whatever hums, and close the window.")
  }
  # Inside the checker's limits but away from the targets: say so, so the next take is better.
  if ($verdict -eq "good" -and $kind -ne "room" -and $m.LoudDb -lt $TARGET_LOUD_DBFS - 4 -and $m.PeakDb -lt $TARGET_PEAK_DBFS - 4) {
    $verdict = "a bit quiet"
    $todo.Add("A bit quiet: the singing sits at $($m.LoudDb) dBFS and peaks at $($m.PeakDb) (aim for about $TARGET_LOUD_DBFS and $TARGET_PEAK_DBFS). Usable; raise the mic level a little for the next take.")
  }
  if ($verdict -eq "good" -and $kind -ne "room" -and $m.PeakDb -gt $TARGET_PEAK_DBFS + 3) {
    $verdict = "a bit loud"
    $todo.Add("A bit loud: peaks at $($m.PeakDb) dBFS, close to the $HOT_PEAK_DBFS limit (about $TARGET_PEAK_DBFS is safer). Usable; lower the mic level a little for the next take.")
  }
  return [pscustomobject]@{ Verdict = $verdict; Todo = $todo }
}

function Write-Report([string] $path, $m, $v) {
  Write-Host ""
  Write-Host "Level report: $(Split-Path $path -Leaf) ($($m.Seconds) s)"
  Write-Host ("  Peak (loudest moment):        {0,7} dBFS   (about {1}; never above {2})" -f $m.PeakDb, $TARGET_PEAK_DBFS, $HOT_PEAK_DBFS)
  Write-Host ("  Singing (loud parts):         {0,7} dBFS   (about {1}; not under {2})" -f $m.LoudDb, $TARGET_LOUD_DBFS, $QUIET_DBFS)
  Write-Host ("  Room (quietest part):         {0,7} dBFS   (-60 or quieter)" -f $m.NoiseDb)
  Write-Host ("  Singing above the room:       {0,7} dB     (at least {1}; under {2} fails)" -f $m.SnrDb, $SNR_WARN_DB, $SNR_FAIL_DB)
  Write-Host ""
  Write-Host "  Verdict: $($v.Verdict.ToUpper())"
  foreach ($t in $v.Todo) { Write-Host "  - $t" }
  Write-Host ""
}

function Find-Mic([string] $want) {
  $ff = Get-Ffmpeg
  $old = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  $out = & $ff -hide_banner -list_devices true -f dshow -i dummy 2>&1 | ForEach-Object { "$_" }
  $ErrorActionPreference = $old
  $mics = @()
  for ($i = 0; $i -lt $out.Count; $i++) {
    if ($out[$i] -match '"(.+)" \(audio\)') {
      $name = $Matches[1]
      $id = $null
      if ($i + 1 -lt $out.Count -and $out[$i + 1] -match 'Alternative name "(.+)"') { $id = $Matches[1] }
      $mics += [pscustomobject]@{ Name = $name; Id = $id }
    }
  }
  return Select-Mic $mics $want
}

function Select-Mic($mics, [string] $want) {
  $refused = @($mics | Where-Object { $_.Name -match $REFUSED_MIC })
  $match = @($mics | Where-Object { $_.Name -like "*$want*" -and $_.Name -notmatch $REFUSED_MIC })
  if ($match.Count -eq 1) { return $match[0] }
  $names = ($mics | ForEach-Object { "    $($_.Name)" }) -join "`n"
  if ($match.Count -gt 1) { throw "More than one microphone matches '$want':`n$names`nGive more of the name with -Device." }
  $why = ""
  if (@($mics | Where-Object { $_.Name -like "*$want*" }).Count -gt 0 -and $refused.Count -gt 0) {
    $why = " (a Realtek or microphone-array device is never used: it processes the sound)"
  }
  throw "No microphone matching '$want'$why. Plug in the AB13X USB microphone. Found:`n$names"
}

# --- main -------------------------------------------------------------------------------------
if ($env:OMU_RECORD_VOICE_LIB) { return } # the tests load the functions only

if ($Analyze) {
  $kind = (Split-Path $Analyze -Leaf).Split("_")[0]
  $m = Measure-Take $Analyze
  Write-Report $Analyze $m (Get-Verdict $m $kind)
  exit 0
}

if (-not $Name) { throw "Give a file name, for example: sing_xx_00" }
$Name = $Name -replace '\.wav$', ''
if ($Name -notmatch $NAME_RE) {
  throw "'$Name' isn't a dataset name: <kind>_<lang>_<nn> in small letters, for example sing_dz_01."
}
New-Item -ItemType Directory -Force $Folder | Out-Null
$path = Join-Path $Folder "$Name.wav"
if (Test-Path $path) { throw "$path already exists: it is never overwritten. Use the next number (for example _02)." }

$mic = Find-Mic $Device
$ff = Get-Ffmpeg
$ffArgs = @("-hide_banner", "-loglevel", "error", "-stats", "-n", "-f", "dshow", "-i", "audio=$($mic.Id)", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s24le", $path)
if ($DryRun) {
  Write-Host "Microphone: $($mic.Name)"
  Write-Host "Would run: ffmpeg $($ffArgs -join ' ')"
  exit 0
}
Write-Host "Microphone: $($mic.Name)"
Write-Host "File: $path"
Write-Host "Stay silent for 2 seconds after the countdown (the room is measured there). Press q to stop."
foreach ($n in 3, 2, 1) { Write-Host "  $n..."; Start-Sleep -Seconds 1 }
Write-Host "  RECORDING (press q to stop)"
& $ff @ffArgs
if (-not (Test-Path $path)) { throw "Nothing was recorded (ffmpeg stopped before writing the file)." }
$kind = $Name.Split("_")[0]
$m = Measure-Take $path
Write-Report $path $m (Get-Verdict $m $kind)
