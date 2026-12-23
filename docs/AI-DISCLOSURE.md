# How AI was used to build OMU, and inside OMU

Two separate questions: **who wrote the project** (AI assistance in the work), and **what AI does in
the product** (AI as part of OMU).

## 1. AI assistance in building OMU

- **AI tools were used in development.** AI coding tools wrote most of the code, the tests and the
  documents, from the owner's brief.
- **What the owner did:** set the goal and the brief, took every product and money decision, approved
  each plan before it was built, ran the GPU sessions and the server, listened to the songs and judged
  them, and recorded their own voice.
- **What was checked by a person, and what wasn't:** the owner reviewed the plans, the look and the
  sound. Not every line of code was read by a person. The automated tests are how the code is checked.

## 2. AI inside the product

| Part | What AI does | Model |
|---|---|---|
| Director, Arranger, Critic, Mixer briefs | Read the idea and the measurements; write the plan, the scores and the notes | DeepSeek (`.env.example`: `LLM_PROVIDER`, `LLM_MODEL`) |
| Session crew (music) | Generates the takes | ACE-Step 1.5 (the 2B turbo model) on a rented GPU |
| Stems, words | Splits the song into parts; transcribes the sung words for the critic | Demucs `htdemucs_ft`; faster-whisper |
| Mixing and mastering | Ordinary signal processing (not AI) driven by the AI's brief | pedalboard, OMU's own code |
| Own voice (off by default) | Separates the song's vocal, then converts it into **the owner's own voice**, from the owner's own recordings | MelBand RoFormer (python-audio-separator) to separate; **Applio** (an RVC model trained on 12.3 min of the owner's recordings) to convert. Seed-VC and YingMusic-SVC did not install, so they were never used |

**What OMU tells the listener:** a song in the owner's voice says:

> Vocals: AI-converted to the owner's own voice. Music: AI-generated.

Voice conversion uses only the owner's own voice, never anyone else's.

**What was not measured:** whether the XL model would be better than the 2B one; how close the
converted voice sounds to the owner (judged by the owner's ear, not by a measurement).

**The voice test:** the test songs were the owner's own private files and one CC0 song. The converted
songs are private test material: never published, and never called OMU songs. No recording, no
voice model and no converted song is in this repository.
