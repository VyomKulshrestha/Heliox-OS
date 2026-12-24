# Roadmap

What the next release holds, what is decided after it, and the later hardware stage. Dates are not promised; the
order is.

## v0.17 (the next release)

Built since v0.16.0 and being finished now. The scope is fixed; no new features go in.

- **Conversation in real time.** Heliox answers out loud as a conversation, with an optional face whose mouth follows
  its voice, and is interrupted by speaking. Measured from the last word to the first sound of the answer:
  [docs/INTERACTION_MODEL.md](docs/INTERACTION_MODEL.md), section 3.
- **The live companion** notices a slip while you type or speak and says so at your next pause
  ([docs/LIVE_BENCH.md](docs/LIVE_BENCH.md)), with catch packs anyone can write
  ([docs/LIVE_CATCHES.md](docs/LIVE_CATCHES.md)) and a list of apps it never reads.
- **Checks after actions.** 85 of the 106 actions that change something have an independent check afterwards, and 15
  more are checked when a plan declares a check ([capabilities.json](capabilities.json)).
- **Replies written as sentences**, and a planner that plans the request in front of it rather than earlier ones.
- **Approval cards that say what each step will do**, and whether it can be undone.
- **Two rounds of safety work:** code, commands and places the system runs by itself follow one set of rules;
  generated code runs isolated or asks; writes into start-up places ask; a trigger's stored steps and a background
  job can do only what the person who made them could; Heliox's own browser goes through the same address check as
  its HTTP requests; a step's child process gets a cleaned environment
  ([docs/SECURITY_DESIGN.md](docs/SECURITY_DESIGN.md)).
- **The project's front door:** this file, [GOVERNANCE.md](GOVERNANCE.md), [docs/EXTENDING.md](docs/EXTENDING.md),
  release checksums and build attestations ([docs/RELEASE_SIGNING.md](docs/RELEASE_SIGNING.md)), and package-manager
  manifests ready for the release ([packaging/](packaging/README.md)).

## Next, already decided

In this order:

1. **Cost before a run.** An estimate of what a task will cost with the chosen model, shown before it runs, beside a
   per-task cap. (Caps exist today: a monthly budget and a per-task limit in Settings and `config.toml`.)
2. **One clarifying question mid-run.** When a step is ambiguous, Heliox asks one question and carries on with the
   answer instead of guessing or stopping.
3. **A consent record for the companion, and an "only these apps" mode.** The live companion keeps a record of what
   you agreed it may read, and can be limited to a list of apps instead of reading every app but the excluded ones.
4. **The slow end of the response time.** Published beside the median: the bench reports it
   ([docs/CONVERSATION_BENCH.md](docs/CONVERSATION_BENCH.md)); a run on a quiet computer is still to come.

Signing (Windows through SignPath, macOS notarisation) starts as soon as the certificates exist; what it needs is in
[docs/RELEASE_SIGNING.md](docs/RELEASE_SIGNING.md). Then the winget manifest and the Homebrew cask can be submitted.

## Later: hardware and the brain interface

This stage comes after the hardware. The software for it exists today and is research only
([docs/NEURAL_INTENT.md](docs/NEURAL_INTENT.md)):

- **What exists in software:** synthetic and recorded EEG, BrainFlow devices and local LSL streams; calibrated,
  observe-only decoding; navigation of Heliox's own window; and selecting one of a fixed set of reversible goals, or
  a goal you wrote out in text beforehand, which then goes through the same plan, approval and checks as any other
  request. A neural input cannot approve a destructive action, and physical control is turned off in code. Settings
  has a Neural Control panel marked research only.
- **What it does not do:** read thoughts, make a medical claim, or show accuracy with a live headset on a person.
  Nothing has been tested on a live headset yet.
- **What comes next, once there is hardware:** an EEG headset bought with the sponsorship goal in
  [docs/SPONSORING.md](docs/SPONSORING.md), a recorded live session, and published latency, false triggers and
  rejections alongside accuracy. Physical control (stages N4 and N5 in NEURAL_INTENT.md) is not planned before an
  independent safety and ethics review.
