# Third-party notices

## Fonts

The web app ships four fonts as files in the repository. Both are licensed under the
**SIL Open Font License, Version 1.1**; each licence travels with the font files:

| Font | Files | Licence file |
|---|---|---|
| Inter (© 2016 The Inter Project Authors) | `apps/web/src/app/fonts/inter-latin-wght.woff2` | [`apps/web/src/app/fonts/LICENSE-Inter.txt`](apps/web/src/app/fonts/LICENSE-Inter.txt) |
| Instrument Serif (© 2022 The Instrument Serif Project Authors) | `apps/web/src/app/fonts/instrument-serif-latin-regular.woff2`, `apps/web/src/app/fonts/instrument-serif-latin-italic.woff2` | [`apps/web/src/app/fonts/LICENSE-InstrumentSerif.txt`](apps/web/src/app/fonts/LICENSE-InstrumentSerif.txt) |
| Cascadia Mono (© 2019 Microsoft Corporation) | `apps/web/src/app/fonts/cascadia-mono-latin-wght.woff2` | [`apps/web/src/app/fonts/LICENSE-CascadiaMono.txt`](apps/web/src/app/fonts/LICENSE-CascadiaMono.txt) |
| IBM Plex Sans Arabic (© 2017 IBM Corp.) | `apps/web/src/app/fonts/ibm-plex-sans-arabic-arabic-400.woff2`, `apps/web/src/app/fonts/ibm-plex-sans-arabic-arabic-600.woff2` | [`apps/web/src/app/fonts/LICENSE-IBMPlexSansArabic.txt`](apps/web/src/app/fonts/LICENSE-IBMPlexSansArabic.txt) |

## Software dependencies and model weights

Licences of the code dependencies are recorded in each package's own metadata (`apps/api/pyproject.toml`,
`apps/gpu/pyproject.toml`, `apps/web/package.json` and their lockfiles). **pedalboard is GPL-3.0**, which is why
this repository is released under GPL-3.0 (see [`LICENSE`](LICENSE)). Model weights have their own licences,
separate from code: see [`apps/gpu/MODELS.md`](apps/gpu/MODELS.md) (the Demucs `htdemucs_ft` weights' licence
is unresolved).

**Open risk before publishing or commercial use: the ACE-Step weights' licence is not formally
settled (checked 2026-11-24).** Personal, non-commercial use is not affected.
- The Hugging Face card says `license: mit` and "You can strictly use the generated music for
  **commercial purposes**", but the weights repos (`ACE-Step/Ace-Step1.5`, `ACE-Step/acestep-v15-xl-turbo`)
  have **no LICENSE file**.
- In HF discussion 27 the ACE-Step team wrote "will add MIT LICENSE for it soon" and that the
  captioner was fine-tuned from Qwen2.5-Omni-7B. No file has been added since. That model's own licence
  isn't checked here.
- GitHub issue 1306: a contributor said the **code** is MIT and that the hosted API's outputs may have
  separate terms. Issue 1392 (whether MIT covers the weights and the outputs) is **open**, with no reply.
- **ACE-Step's responsible-use request** (its README): verify the originality of generated works,
  **clearly disclose AI involvement**, and **obtain permission when adapting protected styles or
  materials**. Songs prompted as "X-style" (an artist's name) are that case.
- Before a public or paid release: settle this (a LICENSE file in the weights repos, or written
  confirmation), and decide how OMU discloses AI involvement.

## Voice conversion tools

None of these is copied into OMU. Each runs **only on the GPU pod**, in its own folder and venv,
installed by `apps/gpu/setup_voice.sh` at a pinned commit, and called as a separate program.
Only the owner's own voice is converted or trained.

| Tool | Pinned | Licence | How OMU uses it |
|---|---|---|---|
| python-audio-separator | v0.49.1 | MIT | the `audio-separator` command, lead vocal and instrumental |
| Kim's MelBand RoFormer weights (`vocals_mel_band_roformer.ckpt`) | as listed by audio-separator v0.49.1 | tagged MIT on its model card (to re-check before any release) | the default separator |
| Demucs `htdemucs_ft` | `demucs` 4.1.0 (see `apps/gpu/MODELS.md`) | code MIT; weights unresolved (see above) | the fallback separator |
| Applio | `804d930` | MIT, plus Applio's Terms of Use | its `core.py` functions, called by `apps/gpu/src/omu_gpu/applio_run.py` with Applio's own Python |
| Seed-VC | `51383ef` (repo archived) | **GPL-3.0** | its own `inference.py` and `train.py` commands; its code is never imported, copied or shipped with OMU |
| YingMusic-SVC | `4974a80` | code MIT; **weights CC-BY-NC-4.0** | its own `my_inference.py` command; **non-commercial use only, never in a paid product** |

**Disclosure.** A song whose vocal was converted says so wherever it is shown:
"Vocals: AI-converted to the owner's own voice. Music: AI-generated." (owner's wording, 2026-12-09).

## Media

The landing page no longer uses the third-party Mux video. It was refused (403) and was
replaced by CSS-only motion on 2026-12-18; the landing makes no third-party request.
OMU ships no media it does not own.
