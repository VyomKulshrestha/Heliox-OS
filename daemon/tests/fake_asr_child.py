"""A stand-in for the recognisers' process, for tests/test_asr_process.py: the real pipe and request loop
(pilot.system.asr_worker.serve) around made-up recognisers that behave as the first argument says.

works              loads anything, and "hears" how many samples it was given
crash_at_load      ends with an access violation when a model is loaded
crash_on_tenth     ends with one while reading the tenth utterance
hangs              loads, then never answers
rubbish            loads, then answers with something that is not an answer
"""

import os
import signal
import sys
import threading

from pilot.system import asr_worker


def access_violation() -> None:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.TerminateProcess(ctypes.c_void_p(-1), ctypes.c_uint(0xC0000005))
    else:
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        os.kill(os.getpid(), signal.SIGSEGV)
    threading.Event().wait(30)  # the end is on its way


def main(mode: str) -> None:
    requests, answers = asr_worker._private_pipes()
    heard = 0

    def handle(request, audio):
        nonlocal heard
        if request["op"] == "load":
            if mode == "crash_at_load":
                access_violation()
            return {}
        heard += 1
        if mode == "hangs":
            threading.Event().wait(60)
        if mode == "rubbish":
            answers.write(b"Segmentation fault, or so it says\n")
            answers.flush()
            threading.Event().wait(60)
        if mode == "crash_on_tenth" and heard == 10:
            access_violation()
        print("a library's own message never lands in an answer")
        return {"segments": [[f"{len(audio)} samples", 0.0]], "language": "en"}

    asr_worker.serve(requests, answers, handle)
    os._exit(0)


if __name__ == "__main__":
    main(sys.argv[1])
