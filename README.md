# H3 Director

A web page that sits in front of ComfyUI and the MiniMax H3 reference-to-video model. You add reference pictures,
videos or sounds, say what should happen in a sentence or two, and it writes the prompt, renders the clip, checks
the result against the prompt and helps you fix what went wrong. Everything runs on your own PC.

## Demo

![A corgi and a small robot make pancakes in a cabin kitchen: a three-clip film](docs/pancake_morning.gif)

This 14-second film came from one sentence and three reference pictures: three chained clips, 7.5 minutes to
render at 864×480 on an RTX 4070 Ti (12 GB). The pictures were generated in the app too.
[The film with sound](docs/pancake_morning_film.mp4) ·
[A 43-second tour: the film, then how it was made](docs/h3_director_demo.mp4)

| | |
|---|---|
| ![The plan](docs/plan.png) **One sentence in, a clip plan out.** A local model wrote these three clips in 28 seconds. | ![The queue](docs/rendering.png) **Clips render as one chain**, in a queue shared by everyone on your network. |
| ![The fidelity report](docs/check.png) **It checks its own work.** Here it caught the dog's legs melting into the counter. | ![Reference Studio](docs/studio.png) **Reference Studio**: new views, faces, clothes and places for a reference. |

![Options](docs/options.png)

**Options**: a model per kind of work, and updates that run a test render and roll back if it fails.

## What it does

- **Video clip**: one shot of up to 15 seconds from your references and an idea.
- **Film**: several clips planned together, rendered as a chain so one flows into the next, and joined.
  A film can take **one soundtrack**: each clip gets its piece of it and the pictures are made to that sound.
- **Still**: one picture (Qwen-Image), which can then be used as a reference.
- **Reference Studio**: change a reference picture (face, clothes, place) and keep the versions.
- **A writer**: a local language model in LM Studio turns your idea into the sections H3 expects. You can choose
  which model does which kind of work.
- **Fidelity check and fixes**: after a render the model compares the result with the prompt, lists what is off,
  and can write and render a fix. See [ITERATING.md](ITERATING.md).
- **A shared queue**: several people on your network can use it; each has their own drafts, references and runs.
- **Updates**: a daily check of ComfyUI, the node packs and the models, with Update now, a test set after each
  update, and Roll back.
- **A walkthrough** on the first visit, ending with **Load the example**: three generated pictures and a written three-clip film ("Pancake morning", the one in the demo above), ready to render. It is also under Options.

## What you need

- Windows 10 or 11. The Director starts ComfyUI and LM Studio's command-line tool the Windows way; it has not been
  run on Linux or macOS.
- An NVIDIA GPU. It was built and tested on an RTX 4070 Ti (12 GB) with 64 GB of RAM.
- [ComfyUI](https://github.com/comfyanonymous/ComfyUI), installed and working.
- [LM Studio](https://lmstudio.ai) for the writer.
- [git](https://git-scm.com/download/win).

## Install

1. Install ComfyUI and LM Studio if you do not have them, and start each once.
2. Get this folder:
   ```powershell
   git clone https://github.com/agonyou/h3-director
   cd h3-director
   ```
3. Close ComfyUI, then run the installer. Give it your ComfyUI folder if it is not `D:\ComfyUI`:
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1 -ComfyDir C:\path\to\ComfyUI
   ```
   It clones the node packs into `custom_nodes\` at the versions this was tested with, installs their Python
   packages into ComfyUI's own Python, writes `extra_paths.yaml` and `start_director.bat`, and downloads the
   MiniMax H3 models into ComfyUI's `models` folder (large files; it resumes if interrupted and checks each one).
   Add `-SkipModels` to leave the models for later (`download_models.ps1`).
4. Get the writer model:
   ```powershell
   lms get google/gemma-4-e4b
   ```
5. Start it:
   ```powershell
   .\start_director.bat
   ```
   and open <http://127.0.0.1:8190>.

### Not covered by the installer

- **Stills and the Reference Studio** use Qwen-Image 2.1. Put these files in ComfyUI's `models` folders yourself:
  `qwen_image_2.1_int8_convrot.safetensors` (diffusion_models), `qwen3vl_8b_int8_convrot.safetensors`
  (text_encoders), `qwen_image_2.1_vae_bf16.safetensors` (vae) and
  `qwen_image_2.1_turbo_lora_avg_rank_178_bf16.safetensors` (loras). Video clips and films work without them.
- **A second writer** is optional: `lms get qwen/qwen4-35b-a3b` adds a larger, more careful and much slower
  model that you can pick per kind of work under **Options…**.

## Using it from other devices

`python comfy_runner.py ui --lan` also lets phones and PCs on your home network open the page (no password on the
home network). If you put it behind a tunnel, visitors through the tunnel must log in with the password in
`.director_password`, which is created on first start. Keep that file to yourself.

## Your files stay yours

Runs, uploads, drafts, references, logs and settings live in this folder and are listed in `.gitignore`.
The update check sends nothing but the public address of each repository it looks at.

## Tests

```powershell
& "<ComfyUI's python>" -m unittest discover -s tests -q
```
The tests use generated pictures and videos and fakes for ComfyUI and the language model; they do not touch the GPU.

## Credits

The Director is glue around other people's work:
[ComfyUI](https://github.com/comfyanonymous/ComfyUI),
MiniMax H3 ([models](https://huggingface.co/Comfy-Org/MiniMax-H3), [turbo LoRA](https://huggingface.co/lightx2v/Minimax-h3-Turbo)),
[ComfyUI-H3-Prompt-IDE](https://github.com/ethanfel/ComfyUI-H3-Prompt-IDE),
[Geiru Context Suite](https://github.com/roycho87/geiru_context_suite) and
[Geiru Audio Splitter](https://github.com/roycho87/geiru_audio_splitter),
[ComfyUI-KJNodes](https://github.com/kijai/ComfyUI-KJNodes),
[ComfyUI-VideoHelperSuite](https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite),
[ComfyUI-MiniMaxH3-Accelerator](https://github.com/skolastick/ComfyUI-MiniMaxH3-Accelerator)
and [LM Studio](https://lmstudio.ai). Each has its own licence.

## Licence

MIT. See [LICENSE](LICENSE).
