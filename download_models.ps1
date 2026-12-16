# Downloads the MiniMax H3 models into ComfyUI's models folder ($env:COMFY_DIR, default D:\ComfyUI), resuming partial files and checking SHA-256.
$ErrorActionPreference = 'Continue'
$models = Join-Path $(if ($env:COMFY_DIR) { $env:COMFY_DIR } else { 'D:\ComfyUI' }) 'models'
$h3 = 'https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main'
$turbo = 'https://huggingface.co/lightx2v/Minimax-h3-Turbo/resolve/main'

$files = @(
    @{ Url = "$h3/vae/minimax_h3_audio_vae_fp32.safetensors"; Dir = 'vae'; Sha = '8e505d95dd1561d47abd43d4238fd40d9bb1ae9e147ed0a4cba778d76ae4db48' },
    @{ Url = "$h3/vae/minimax_h3_video_vae_int8_convrot.safetensors"; Dir = 'vae'; Sha = '52a2c8c73583c86e4f41cdcce3a6ad0ea562987bc0bf3d60a0cef5f5c8e60c0e' },
    @{ Url = "$turbo/minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors"; Dir = 'loras'; Sha = '6a56f41ab4229c9dd845b9501bbd475ee57e112d846cf2e819d534a1ae928c5a' },
    @{ Url = "$h3/text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"; Dir = 'text_encoders'; Sha = '35a88d51044231fe332301d7a62aa81e3f2cba62febeb446e2c1e3e0ef76f2c6' },
    @{ Url = "$h3/diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors"; Dir = 'diffusion_models'; Sha = '9255f52b6677845ad238f20dfaafa94727053694127ab7f255c048f0f9365779' }
)

$failed = 0
foreach ($f in $files) {
    $name = Split-Path $f.Url -Leaf
    $dest = Join-Path (Join-Path $models $f.Dir) $name
    if (Test-Path $dest) { Write-Output "SKIP $name (already there)"; continue }
    New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
    $part = "$dest.part"
    # Re-run curl after a dropped connection; -C - resumes from the partial file each time.
    for ($try = 1; $try -le 30; $try++) {
        curl.exe -sS -L --fail -C - -o $part $f.Url
        if ($LASTEXITCODE -eq 0) { break }
        Start-Sleep -Seconds 5
    }
    if ($LASTEXITCODE -ne 0) { Write-Output "FAIL $name (curl exit $LASTEXITCODE)"; $failed++; continue }
    if ((Get-FileHash $part -Algorithm SHA256).Hash -ne $f.Sha) { Write-Output "FAIL $name (checksum mismatch; left as .part)"; $failed++; continue }
    Move-Item $part $dest
    Write-Output "OK $name"
}
Write-Output "Finished, $failed failed"
exit $failed
