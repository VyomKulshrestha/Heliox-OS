# Governance

How decisions about Heliox are made today, how that will change as more people maintain it, and what will stay free
whatever happens to the project.

## Who decides today

Heliox has one maintainer, listed in [MAINTAINERS](MAINTAINERS). The maintainer:

- reviews and merges pull requests, and owns the paths in [`.github/CODEOWNERS`](.github/CODEOWNERS) (the plugin
  marketplace, release signing and the funding pages), which cannot merge without that review;
- decides what goes into a release and publishes it through the release workflow;
- handles security reports as [SECURITY.md](SECURITY.md) describes.

Decisions are made in the open where they can be: in issues and pull requests, with the reason written down. A
decision that changes what Heliox may do on someone's computer (a new kind of action, a change to approvals, what is
read or sent where) is written into the docs that describe it, [docs/SECURITY_DESIGN.md](docs/SECURITY_DESIGN.md)
first, in the same pull request.

If you disagree with a decision, say so in the issue or pull request. The maintainer answers with a reason.

## How someone becomes a maintainer

A contributor whose changes have been merged over several months, who has reviewed other people's pull requests well,
and who knows one area (the daemon, the window, the Rust shell, an operating system, a kind of extension) can be
asked, or can ask, to become a maintainer of that area. The current maintainers agree, the change is made in a pull
request to `MAINTAINERS` and `.github/CODEOWNERS`, and the new maintainer gets review rights for that area.

Once there are three or more maintainers, a change to this file, to what stays free (below), or to the licence needs
the agreement of a majority of them, recorded in the pull request.

## What will never be put behind payment

If any part of Heliox is ever sold (a hosted service, support, something for organisations), it will add
convenience or someone's time. It will never make the free version less safe, less informed or less private. These
stay free and open source, under the same licence as the rest of Heliox:

- approvals, and the reviewers that check a plan before it runs;
- the checks after each action;
- undo, and everything it keeps to put things back;
- signed task receipts, and the command that verifies them;
- the choice of which apps Heliox may read by itself: before you choose, none is read; with "Every app except these",
  an app on the list is not read; with "Only these apps", an app that is not on the list is not read; and in both,
  password fields, password managers and Heliox's own window are never read;
- local models and local speech, with the same standing as cloud ones;
- exporting and deleting your data (Settings > Your data, and Settings > "Remove Heliox's files");
- cost caps on model use;
- the accessibility inputs: voice, gaze and gesture.

A change to this list can only add to it.

## Licence

Heliox is released under the [MIT License](LICENSE). Contributions are accepted under the same licence.
