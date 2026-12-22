# AgentBench dataset releases

Schema version 1. The registry is independent of the live voice worker and requires no hosted credentials. It records immutable, content-checked dataset releases.

| Release | Audio cases | Text cases | Development | Held-out |
|---|---:|---:|---:|---:|
| voice-en@1.0.0 | 20 | 4 | 19 | 5 |
| voice-hi@1.0.0 | 20 | 4 | 19 | 5 |
| voice-hinglish@1.0.0 | 20 | 4 | 19 | 5 |

There are 72 cases, 60 WAV assets, 24 text turns and 9 multi-turn cases. All recordings and customer references are synthetic. The 60 speech cases follow the multilingual speech target on page 13 of the project blueprint; noise/accents, telephone audio, other business workflow and failure collections are later work. Synthetic speech reflects installed macOS Rishi and Lekha voices, so speaker diversity and human pronunciation are limited. The authored reference transcript is synthesis input and may differ from acoustic pronunciation or an ASR hypothesis.

## Format

The checked-in registry maps `dataset_id@version` to a manifest path and SHA-256 digest. Each directory `<dataset_id>/<version>/` contains a manifest, a JSONL cases file and relative WAV paths. The manifest declares schema version, dataset identity, release, description, languages, provenance, cases filename, case count and SHA-256. Each case has a stable identifier, language (en, hi or hinglish), split (dev or held_out), scenario family, tags and one or more ordered turns.

Each turn contains an input and expected labels:

- Text input has `kind: text` and `text`.
- Audio input has `kind: audio`, `reference_transcript`, and an audio object with relative path, SHA-256, PCM16 encoding, sample rate, channels, frame count, synthetic/consented source, generator, optional voice and opaque consent reference. Non-speech audio may have an empty reference transcript.
- Expected labels include `intent`, `outcome`, independent `answer_guidance`, `required_facts`, ordered `expected_tools` with arguments, optional `workflow_state`, `prohibited_actions`, and `expected_citations`.

The current local support baseline has no customer records or business tools. Therefore the supplied labels ask for references, recall fictional references, acknowledge requests, explain unavailable information and decline unauthorized actions. They expect zero business tool calls and zero citations for unavailable evidence. They are authored independently of provider results. Future evaluation adapters and deterministic assertions will consume these labels.

See [schema.py](../src/voiceresolve/agentbench/schema.py) for exact validation and [registry.py](../src/voiceresolve/agentbench/registry.py) for integrity checking.

## Release policy

- Resolve an explicit `major.minor.patch` version for reproducible experiments. When omitted, the registry resolves the highest numeric registered version and reports it.
- A release is immutable. Manifests, JSONL files and WAV hashes must match; paths must remain within their version directory, identifiers must be unique, and audio format/duration metadata is validated.
- Keep related scenario families in the same split across languages and versions. Identical audio hashes cannot cross splits. Held-out scenarios must remain outside development tuning.
- Register new versions using `python -m voiceresolve.agentbench register datasets/<dataset_id>/<version>/manifest.json`. Registering the identical release is idempotent; changed content requires a new version.
- Rebuild synthetic assets using `PYTHONPATH=src python scripts/build_multilingual_datasets.py --version 1.0.1` (macOS with installed Rishi and Lekha). Generated releases are never overwritten; registration of the three releases is atomic. The exact original WAVs and hashes should be used to reproduce version 1.0.0 because OS voice versions may change.
- Use only synthetic or consented audio, with opaque consent references for consented sources. Do not include private customer records, personal identifiers or credentials in evaluation assets.

### Optional speech interval labels

An audio input may include `"speech_interval_ms": [start, end]` in milliseconds for one annotated utterance extent, with `0 <= start < end <= duration`. An empty list marks confirmed silence; omission or null indicates missing timing annotation. Use independently established reference labels for precision, recall, F1 and endpoint delay. The three existing 1.0.0 releases remain immutable and lack such annotations. A future annotated revision should receive its own registered version.
