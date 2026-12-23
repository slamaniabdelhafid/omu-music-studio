<p align="center">
  <img src="assets/omu-banner.svg" alt="OMU, One Man Union: the logo and the line One person. A whole production., next to sound bars that slowly breathe" width="100%">
</p>

# OMU (One Man Union)

**A multi-agent music production system for one person.** You describe a song in plain words. OMU plans it,
makes three takes, picks the best one, mixes it, masters it, and can sing it in **your own voice**.

> **Vocals: AI-converted to the owner's own voice. Music: AI-generated.**

Made by **Slamani Abdelhafid**.

<p align="center"><img src="assets/omu-divider.svg" alt="" width="100%"></p>

## Why OMU

| Problem | OMU's answer |
|---|---|
| One person needs many separate tools to finish a song | One browser app: idea, takes, mixing, mastering, export |
| A generation model gives one result and little control | A 9-stage agent pipeline with a Critic that scores the takes |
| A rented GPU costs money and can run by mistake | A cost guard with hard limits that stops and deletes the GPU pod |
| The model sings with someone else's voice | Voice conversion into the owner's own voice (off by default) |

## How it works

<p align="center">
  <img src="assets/omu-pipeline.svg" alt="The OMU pipeline: Director, Arranger, Session crew with three takes, Critic, Mixer and Mastering, with a light moving from the first role to the last" width="100%">
</p>

Six roles run the nine stages of one [LangGraph](https://github.com/langchain-ai/langgraph) pipeline:

| Role | Stages | What it does |
|---|---|---|
| **Director** | 1 Direction, 2 Reference analysis, 3 Sample analysis | turns your text into a brief |
| **Arranger** | 4 Blueprint | builds the plan of the song: sections, tempo, key |
| **Session crew** | 5 Generation | makes **three takes** with ACE-Step 1.5 on a rented GPU |
| **Critic** | 6 Critic, 7 Selection | scores the takes by measurements and chooses one |
| **Mixer** | 8 Mixing | balances the parts |
| **Mastering** | 9 Mastering | finishes the sound |

Every stage saves its result, so it is not a black box: you can open any stage and see what it did. An edit
restarts only the stages it needs (**regeneration**), and the song keeps its id, its title and its chat history.

## Architecture

<p align="center">
  <img src="assets/omu-architecture.svg" alt="Where OMU runs: your PC runs only a browser and reaches the server through an SSH tunnel; the server runs the web app, the API, the worker, PostgreSQL, Redis, Qdrant and the audio files, with the app ports on loopback only; it reaches a rented RTX 4090 GPU pod only during a session, and DeepSeek for the planning agents" width="100%">
</p>

- **Your PC** runs only a browser and reaches the server through an SSH tunnel.
- **The server** (a Hetzner machine) is not visible from the internet: its app ports listen on loopback only,
  and only the worker talks to the GPU.
- **The GPU** (an RTX 4090 on RunPod) is rented **only during a session**. Between sessions, mock versions run
  and no GPU money is spent.

## Studio

A multitrack editor in the browser: recording, editing, mixing, effects and export.

<p align="center">
  <img src="docs/studio/guide/img/01-first-open.jpg" alt="The OMU Studio with a made-up song, Night Drive: four tracks (AI Vocals, Drums, Original mix, My Vocals) on a timeline, the transport and tempo at the top, and the mixer with a master limiter at the bottom" width="100%">
</p>

<table>
  <tr>
    <td width="33%"><img src="docs/studio/guide/img/10-record-panel.jpg" alt="The Record vocals panel: headphones and microphone checks, the microphone list, input gain, count-in and a Record button"></td>
    <td width="33%"><img src="docs/studio/guide/img/06-clip-panel.jpg" alt="The clip panel: clip volume and fades, and the vocal processing cards Clean vocals, Enhance vocals, AI Mix vocal with instrumental and AI Master recording"></td>
    <td width="33%"><img src="docs/studio/guide/img/13-export.jpg" alt="The Export dialog: WAV 24-bit or MP3, and an option to export every track on its own"></td>
  </tr>
</table>

<sub>Screenshots of the real Studio with made-up development data ("Night Drive"). The full beginner's guide is
[apps/web/public/guide/OMU-Studio-Guide.pdf](apps/web/public/guide/OMU-Studio-Guide.pdf).</sub>

- **Clean vocals** removes room noise without damaging the voice.
- A real problem found and fixed: *AI Mix* and *AI Master* raised the room noise by up to **24 dB**. With
  denoise, a gap expander, a limiter and fades, the gaps became **10–13 dB quieter** and the voice changed by
  **no more than 0.4 dB**.

## Voice conversion

OMU can convert the vocal into the owner's own voice with [Applio](https://github.com/IAHispano/Applio) (RVC).

- **Own voice only.** Other people's voices are not used. The feature is **off by default**.
- Training data: 14 takes, **12.3 minutes** (4.1 minutes cleaned). Training: **300 epochs, 50 minutes** on one GPU.
- The method was tested in session S3 on private test songs (the owner's own files and one CC0 song). They are
  not OMU songs and are not published. A before/after comparison of the same 9.6 seconds was measured: after
  the conversion, 95 % of the energy is below **4.2 kHz**, against **6.3 kHz** before.
- Voice similarity was judged by ear. **No objective similarity metric was measured.**

## Cost guard

<p align="center">
  <img src="assets/omu-cost-guard.svg" alt="The cost guard: a meter at $8.45 of the $20 limit, and the limits: $20 in total, $12 a week, 180 minutes a session, a stop after 30 minutes idle, a check every 5 minutes" width="100%">
</p>

A rented GPU costs almost one dollar an hour, so protection is part of the design:

- total limit **$20**, weekly limit **$12**, a limit per session, **180 minutes** maximum, and a stop after
  **30 minutes** idle; the guard checks every **5 minutes**;
- when a limit is reached, the guard stops the rental and deletes the pod;
- spent in total: **$8.45 of $20**.

## Results

| What | Result |
|---|---|
| GPU sessions on a real RTX 4090 | 3 (12, 17 and 19 December) |
| Blind A/B bench (session S2) | 54 takes, 52 GPU jobs, 0 errors |
| Voice conversion (session S3) | Applio made 3 songs |
| Automated tests | 1,089 passed (web 142, browser 47, API 792, GPU 108) |

## Honest limits

- The blind A/B samples were generated, but they were **not compared by listening**, so no quality winner is claimed.
- Voice conversion was tested with **one method** (Applio) and a **small** training set (12.3 minutes; the
  recording guide asks for 25–35). Seed-VC and YingMusic did not install.
- Voice conversion was tested **separately**, on private test songs. The **whole chain** (a song made by OMU,
  then converted inside the system) was **not tested in experiments**.
- 285 integration tests did not run, because the development PC has no Docker.

<p align="center"><img src="assets/omu-divider.svg" alt="" width="100%"></p>

## Quick start

The API's unit tests run without Docker, without a GPU and without any paid service. They need Python 3.12
with the API's dependencies (`apps/api/pyproject.toml`, locked in `apps/api/uv.lock`):

```bash
cd apps/api
python -m pytest -m "not integration" -q     # every provider is a mock: nothing is contacted
```

Running the whole app needs Docker (PostgreSQL, Redis, Qdrant), Node.js for the web app, and a rented GPU
for real generation: see `.env.example`, `scripts/setup.sh`, `apps/gpu/` and [ops/README.md](ops/README.md).
Every provider in `.env.example` is a mock by default.

## Project layout

```
apps/api/    FastAPI backend: the LangGraph pipeline, the agents, the cost guard, the worker, tests
apps/web/    Next.js web app: create, library, song page, the Studio
apps/gpu/    the GPU service that runs on the rented pod (ACE-Step, Demucs, faster-whisper, voice tools)
ops/         server scripts, systemd units, admin SQL, the PC recording helper
scripts/     local setup (setup.sh, setup.ps1)
docs/        the AI disclosure and the Studio guide's screenshots
assets/      the pictures in this README
```

## Built with

| Area | Tools |
|---|---|
| Agents | [LangGraph](https://github.com/langchain-ai/langgraph), DeepSeek (planning) |
| Music generation | ACE-Step 1.5 |
| Source separation | Demucs, Mel-Band RoFormer |
| Speech recognition | faster-whisper (Whisper large-v3) |
| Voice conversion | Applio (RVC) |
| Audio effects | pedalboard |
| Web and API | Next.js, FastAPI, arq worker |
| Data | PostgreSQL, Redis, Qdrant |
| Infrastructure | Hetzner server, RunPod GPU |

## Privacy and safety

- No voice recordings, reference songs, voice models or personal data are stored in this repository.
- Secrets are never committed: they live only in a local `.env` (see `.env.example`). Server-specific values in
  `ops/` are placeholders such as `<SERVER_ADMIN_ALIAS>`, explained in [ops/README.md](ops/README.md).
- AI involvement is always disclosed: *Vocals: AI-converted to the owner's own voice. Music: AI-generated.*
- AI tools were used in development: see [docs/AI-DISCLOSURE.md](docs/AI-DISCLOSURE.md).

## Licence

OMU is released under the **GNU General Public License v3.0** ([LICENSE](LICENSE)), because it uses
[pedalboard](https://github.com/spotify/pedalboard), which is GPL-3.0. The other components keep their own
licences (Applio MIT, python-audio-separator MIT, the fonts SIL OFL 1.1, and so on); some model weights have
licences of their own, and a few are unresolved: see [NOTICES.md](NOTICES.md).

## Credits

OMU uses open-source models and libraries: ACE-Step, Demucs, Mel-Band RoFormer, Whisper and faster-whisper,
Applio, LangGraph and pedalboard. Please check each project's own licence before you reuse it. More in
[CREDITS.md](CREDITS.md).

## Author

**Slamani Abdelhafid**
