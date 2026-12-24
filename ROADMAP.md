# Roadmap

What the last two versions hold, what is decided after them, and the later hardware stage. Dates are not promised; the
order is.

## v0.18

Built since v0.17.0:

- **One clarifying question.** When a request fits two to four files, folders or triggers equally well and a wrong pick
  would change something, Heliox asks which one is meant and waits
  ([docs/INTERACTION_MODEL.md](docs/INTERACTION_MODEL.md), "Which one do you mean?"). It asks when the plan is made; a
  question in the middle of a run is not built.
- **What a task has cost, and a limit.** The plan and approval cards show what the request has spent on model calls and,
  once 5 earlier tasks like it have finished, the range those cost to run. A limit can be set for one task or for every
  task ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)). A price for a task with no earlier ones like it is not built.
- **A choice of which apps Heliox reads by itself, and its record.** "Every app except these", "Only these apps" or "None
  for now", checked on every read, with each change written down. A new install reads no app by itself before the choice
  is made ([docs/SECURITY_DESIGN.md](docs/SECURITY_DESIGN.md)).
- **A dropped document that cannot be read says why**, and a PDF is read in a process of its own.
- **Speech recognition in a process of its own**, so a crash in it does not end Heliox
  ([docs/RELIABILITY.md](docs/RELIABILITY.md)), and speech output through WASAPI on Windows, with MME as the way back.
- **Fewer looks at the screen while nothing happens**, and none while it is locked or off
  ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#how-often-heliox-looks-at-the-screen)).
- **One form for system schedules** on Windows, macOS and Linux, and a step that cannot be done is named before the plan
  runs ([docs/SECURITY_DESIGN.md](docs/SECURITY_DESIGN.md)).

## v0.17 (released)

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

- **The slow end of the response time.** Published beside the median: the bench reports it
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
