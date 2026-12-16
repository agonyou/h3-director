# Sets up the Director from nothing but a ComfyUI install: node packs, Python packages, the path file, the H3 models,
# and a start file. Run it again at any time; it skips what is already there.
#
#   powershell -ExecutionPolicy Bypass -File install.ps1                     ComfyUI in D:\ComfyUI
#   powershell -ExecutionPolicy Bypass -File install.ps1 -ComfyDir C:\AI\ComfyUI
#   powershell -ExecutionPolicy Bypass -File install.ps1 -SkipModels         everything except the model downloads
param([string]$ComfyDir = $(if ($env:COMFY_DIR) { $env:COMFY_DIR } else { 'D:\ComfyUI' }), [switch]$SkipModels)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$problems = @()

Write-Output "Director folder: $here"
Write-Output "ComfyUI folder:  $ComfyDir"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Write-Output "STOP: git is not installed (https://git-scm.com/download/win)."; exit 1 }
if (-not (Test-Path (Join-Path $ComfyDir 'main.py'))) {
    Write-Output "STOP: no ComfyUI in $ComfyDir. Install ComfyUI first (https://github.com/comfyanonymous/ComfyUI), then run this again with -ComfyDir <its folder>."
    exit 1
}
$py = Join-Path $ComfyDir '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { $py = Join-Path $ComfyDir 'venv\Scripts\python.exe' }
if (-not (Test-Path $py)) { $py = Join-Path (Split-Path $ComfyDir) 'python_embeded\python.exe' }      # the portable build
if (-not (Test-Path $py)) { Write-Output "STOP: could not find ComfyUI's own Python (.venv, venv or python_embeded)."; exit 1 }
Write-Output "ComfyUI's Python: $py"
$tcp = New-Object Net.Sockets.TcpClient
try { $tcp.Connect('127.0.0.1', 8188); $running = $true } catch { $running = $false } finally { $tcp.Close() }
if ($running) { Write-Output "STOP: ComfyUI is running (port 8188). Close it first: packages cannot be installed into a Python that is in use."; exit 1 }

# 1. The node packs the Director's workflows use, at the versions it was tested with.
$packs = @(
    @{ Name = 'ComfyUI-H3-Prompt-IDE';         Url = 'https://github.com/ethanfel/ComfyUI-H3-Prompt-IDE';            Commit = 'c1667471203bc3afd0385e0711230ec968ff3dae' },
    @{ Name = 'ComfyUI-KJNodes';               Url = 'https://github.com/kijai/ComfyUI-KJNodes';                     Commit = '01cec8f4519e35fdbd4f3e40c8e72bcf3fe692db' },
    @{ Name = 'ComfyUI-VideoHelperSuite';      Url = 'https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite';      Commit = '775ae691ecbab6a6d09a2c186f95d130cf8a10d3' },
    @{ Name = 'geiru_context_suite';           Url = 'https://github.com/roycho87/geiru_context_suite';              Commit = 'a4a74cc00c6555eeaeb22d85ffea6fd3bdcc04c3' },
    @{ Name = 'geiru_audio_splitter';          Url = 'https://github.com/roycho87/geiru_audio_splitter';             Commit = 'f31b7e89cf56409d32eff9ad6c1e209fc2f202d0' },
    @{ Name = 'ComfyUI-MiniMaxH3-Accelerator'; Url = 'https://github.com/skolastick/ComfyUI-MiniMaxH3-Accelerator'; Commit = '9ced63c' }
)
$nodes = Join-Path $here 'custom_nodes'
New-Item -ItemType Directory -Force $nodes | Out-Null
$ErrorActionPreference = 'Continue'
foreach ($p in $packs) {
    $dir = Join-Path $nodes $p.Name
    if (Test-Path $dir) { Write-Output "SKIP nodes $($p.Name) (already there)" }
    else {
        git clone -q $p.Url $dir
        if ($LASTEXITCODE -ne 0) { $problems += "could not clone $($p.Name)"; continue }
        git -C $dir checkout -q $p.Commit
        if ($LASTEXITCODE -ne 0) { $problems += "$($p.Name): the tested version $($p.Commit) was not found; the newest is in place" }
        Write-Output "OK   nodes $($p.Name)"
    }
    $req = Join-Path $dir 'requirements.txt'
    if (Test-Path $req) {
        & $py -m pip install -q --disable-pip-version-check -r $req
        if ($LASTEXITCODE -ne 0) { $problems += "requirements of $($p.Name) did not install" }
    }
}

# 2. What the Director itself imports.
& $py -m pip install -q --disable-pip-version-check imageio-ffmpeg psutil pillow av
if ($LASTEXITCODE -ne 0) { $problems += "the Director's own Python packages did not install" }

# 3. Tell ComfyUI where the node packs are.
$yaml = "# Written by install.ps1: ComfyUI loads the node packs in this folder's custom_nodes/.`nh3_director:`n    base_path: $($here -replace '\\', '/')`n    custom_nodes: custom_nodes`n"
[IO.File]::WriteAllText((Join-Path $here 'extra_paths.yaml'), $yaml)
Write-Output "OK   extra_paths.yaml"

# 4. One file that starts both ComfyUI and the Director.
$bat = "@echo off`r`nset COMFY_DIR=$ComfyDir`r`nstart `"ComfyUI`" `"$py`" `"$ComfyDir\main.py`" --listen 127.0.0.1 --port 8188 --extra-model-paths-config `"$here\extra_paths.yaml`"`r`n`"$py`" `"$here\comfy_runner.py`" ui`r`npause`r`n"
[IO.File]::WriteAllText((Join-Path $here 'start_director.bat'), $bat)
Write-Output "OK   start_director.bat"

# 5. The MiniMax H3 models (large; resumes when interrupted, and checks every file).
if ($SkipModels) { Write-Output "SKIP models (-SkipModels). Later: run download_models.ps1" }
else {
    $env:COMFY_DIR = $ComfyDir
    & (Join-Path $here 'download_models.ps1')
    if ($LASTEXITCODE -ne 0) { $problems += "$LASTEXITCODE model file(s) did not download; run download_models.ps1 again" }
}

# 6. The writer runs in LM Studio. This script does not install it.
$lms = Join-Path $env:USERPROFILE '.lmstudio\bin\lms.exe'
Write-Output ""
if (Test-Path $lms) { Write-Output "LM Studio found. If you do not have the writer model yet, get it with:  lms get google/gemma-4-e4b" }
else { Write-Output "LM Studio not found. Install it from https://lmstudio.ai, start it once, then get the writer model:  lms get google/gemma-4-e4b" }

Write-Output ""
if ($problems.Count) { Write-Output "Finished with problems:"; $problems | ForEach-Object { Write-Output "  - $_" }; exit 1 }
Write-Output "Finished. Start everything with start_director.bat, then open http://127.0.0.1:8190"
exit 0
