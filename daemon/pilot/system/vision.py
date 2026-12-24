"""Screen Understanding — OCR, element detection, screen analysis.

Combines screenshot capture with OCR engines per platform:
  - Windows: WinRT OCR (built-in Win10+), tesseract CLI, EasyOCR
  - macOS:   Vision framework (built-in), tesseract CLI, EasyOCR
  - Linux:   tesseract CLI, EasyOCR
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from pilot.config import PilotConfig
from pilot.system.http_client import create_httpx_client
from pilot.system.platform_detect import CURRENT_PLATFORM, Platform, run_command
from pilot.timeouts import bounded

logger = logging.getLogger("pilot.system.vision")

VISION_MAX_DIMENSION = 1600
VISION_CLOUD_TIMEOUT_SECONDS = 10.0
VISION_LOCAL_TIMEOUT_SECONDS = 4.0
VISION_OCR_TIMEOUT_SECONDS = 2.0
VISION_FOREGROUND_TIMEOUT_SECONDS = 1.0

# ──────────────────────────────────────────────────────────────────────
#  Screenshot capture
# ──────────────────────────────────────────────────────────────────────


def _resize_png_for_vision(data: bytes, max_dimension: int) -> bytes:
    """Bound a screenshot before network inference while preserving detail."""
    from io import BytesIO

    from PIL import Image

    with Image.open(BytesIO(data)) as image:
        if max(image.size) <= max_dimension:
            return data
        bounded = image.copy()
        bounded.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
        output = BytesIO()
        bounded.save(output, format="PNG", optimize=True)
        return output.getvalue()


async def _capture_screenshot_bytes(
    region: tuple[int, int, int, int] | None = None,
    *,
    max_dimension: int | None = None,
) -> bytes:
    """Capture screenshot and return PNG bytes."""
    if sys.platform.startswith("linux"):
        from pilot.system import portal

        if portal.wayland_session():
            # Wayland: only the desktop's Screenshot portal may read the screen (pyautogui and scrot see nothing).
            data = await asyncio.to_thread(portal.capture_png, region)
            if data:
                return _resize_png_for_vision(data, max_dimension) if max_dimension else data
    try:
        from io import BytesIO

        import pyautogui

        from pilot.system import screen_guard

        screen_guard.check("a picture of the screen", pyautogui.screenshot)
        img = pyautogui.screenshot(region=region)
        buf = BytesIO()
        img.save(buf, format="PNG")
        data = buf.getvalue()
        return _resize_png_for_vision(data, max_dimension) if max_dimension else data
    except Exception as e:
        logger.debug(f"pyautogui screenshot failed ({e}), falling back to system command")
        # Fallback: capture via system command and read file
        folder = _scratch_folder()
        tmp = os.path.join(folder, "screen.png")
        from pilot.system.screen import screenshot

        try:
            await screenshot(tmp)
            data = Path(tmp).read_bytes()
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        return _resize_png_for_vision(data, max_dimension) if max_dimension else data


# ──────────────────────────────────────────────────────────────────────
#  Main OCR entry point
# ──────────────────────────────────────────────────────────────────────


def _scratch_folder() -> str:
    """A new private folder for one read's temporary files. Names built from the process id were shared by two
    reads at once in one daemon (Live's screen read and a request's): each overwrote the other's image, and the
    first one's cleanup deleted the second's file."""
    return tempfile.mkdtemp(prefix="pilot_ocr_")


class OCRUnavailableError(RuntimeError):
    """No fast OCR engine worked and the caller did not allow the slow fallback."""


async def screen_ocr(
    region: tuple[int, int, int, int] | None = None,
    language: str = "eng",
    allow_slow_fallback: bool = True,
    picture: bytes | None = None,
) -> str:
    """Extract ALL text from the screen (or a region) using OCR.

    region: (left, top, width, height) or None for full screen.
    picture: a PNG to read in place of the screen (one window's own picture); the screen is then not captured.
    Returns all detected text.

    Tries platform-native OCR first, then Tesseract, then EasyOCR, then
    pytesseract. With allow_slow_fallback=False only the native engine and the
    Tesseract CLI run (a periodic caller must not start a 20 second CPU job on
    every tick); if neither works, OCRUnavailableError is raised.
    """
    img_bytes = picture if picture is not None else await _capture_screenshot_bytes(region)
    if CURRENT_PLATFORM == Platform.MACOS:
        # Without Screen Recording macOS hands over only the wallpaper (the capture above is what makes it show
        # its prompt the first time): say so instead of finding no text.
        from pilot.system.macos_permissions import screen_reading_blocked

        blocked = screen_reading_blocked()
        if blocked:
            if not allow_slow_fallback:
                raise OCRUnavailableError(blocked)
            return f"[OCR unavailable: {blocked}]"
    errors: list[str] = []

    # ── Platform-native OCR ──────────────────────────────────────────
    # A native engine that ran cleanly is the answer even when the screen has
    # no text: falling through would load EasyOCR (torch) for nothing.
    if CURRENT_PLATFORM == Platform.WINDOWS:
        try:
            result = await _ocr_windows_native(img_bytes)
            logger.info("OCR succeeded via Windows native (WinRT)")
            return result
        except Exception as e:
            errors.append(f"Windows native OCR: {e}")
            logger.debug("Windows native OCR failed: %s", e)

    elif CURRENT_PLATFORM == Platform.MACOS:
        try:
            result = await _ocr_macos_native(img_bytes)
            logger.info("OCR succeeded via macOS Vision framework")
            return result
        except Exception as e:
            errors.append(f"macOS Vision OCR: {e}")
            logger.debug("macOS Vision OCR failed: %s", e)

    # ── Tesseract CLI (cross-platform, no Python wrapper needed) ─────
    ran_clean = False  # an engine ran without error and found no text
    try:
        result = await _ocr_tesseract_cli(img_bytes, language)
        ran_clean = True
        if result and result.strip():
            logger.info("OCR succeeded via tesseract CLI")
            return result
        if not allow_slow_fallback:
            return result
    except Exception as e:
        errors.append(f"Tesseract CLI: {e}")
        logger.debug("Tesseract CLI failed: %s", e)

    if not allow_slow_fallback:
        raise OCRUnavailableError("; ".join(errors) or "no fast OCR engine available")

    # ── EasyOCR (CPU; see _easyocr_reader) ───────────────────────────
    try:
        result = await _ocr_easyocr(img_bytes, language)
        ran_clean = True
        if result and result.strip():
            logger.info("OCR succeeded via EasyOCR")
            return result
    except ImportError:
        errors.append("EasyOCR: not installed")
    except Exception as e:
        errors.append(f"EasyOCR: {e}")
        logger.debug("EasyOCR failed: %s", e)

    # ── pytesseract Python wrapper ───────────────────────────────────
    try:
        result = await _ocr_pytesseract(img_bytes, language)
        ran_clean = True
        if result and result.strip():
            logger.info("OCR succeeded via pytesseract")
            return result
    except ImportError:
        errors.append("pytesseract: not installed")
    except Exception as e:
        errors.append(f"pytesseract: {e}")
        logger.debug("pytesseract failed: %s", e)

    # ── All engines failed ───────────────────────────────────────────
    if ran_clean:
        # An engine ran cleanly and found no text: the screen has none, which is an answer, not a failure.
        return ""
    install_hint = _get_install_hint()
    logger.warning("No OCR engine available.")
    return f"[OCR unavailable on this system. Tried: {'; '.join(errors)}. To fix: {install_hint}]"


def _get_install_hint() -> str:
    """Return platform-specific install instructions."""
    if CURRENT_PLATFORM == Platform.WINDOWS:
        return (
            "Windows 10/11 native OCR should work automatically. "
            "If it fails, install Tesseract: "
            "winget install UB-Mannheim.TesseractOCR  OR  "
            "pip install easyocr"
        )
    elif CURRENT_PLATFORM == Platform.MACOS:
        return (
            "macOS Vision framework should work automatically (10.15+). "
            "If it fails: brew install tesseract  OR  pip install easyocr"
        )
    else:
        return (
            "Install tesseract: sudo apt install tesseract-ocr  OR  sudo dnf install tesseract  OR  pip install easyocr"
        )


# ──────────────────────────────────────────────────────────────────────
#  Windows native OCR (WinRT)
# ──────────────────────────────────────────────────────────────────────


# Windows OCR through WinRT, as a constant script in a file; the image's path is passed as the script's argument,
# so no quote in it (a user name such as O’Brien, typographic or not) can end a string and become code.
_WINDOWS_OCR_SCRIPT = r"""
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime

    # Load WinRT types
    [void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
    [void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
    [void][Windows.Storage.StorageFile, Windows.Foundation, ContentType=WindowsRuntime]

    # Helper to await WinRT async operations
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and
        $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]

    Function Await($WinRtTask, $ResultType) {
        $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
        $netTask = $asTask.Invoke($null, @($WinRtTask))
        $netTask.Wait(-1) | Out-Null
        $netTask.Result
    }

    # Open image file
    $imgPath = $args[0]  # the image's path is an argument, never part of the script
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])

    # Open stream and create decoder
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])

    # Create OCR engine and recognize
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if ($engine -eq $null) {
        Write-Error "OCR engine could not be created"
        exit 1
    }
    $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])

    # Output text
    Write-Output $result.Text

    # Cleanup
    $stream.Dispose()
} catch {
    Write-Error $_.Exception.Message
    exit 1
}
"""


async def _ocr_windows_native(img_bytes: bytes) -> str:
    """Use Windows 10/11 built-in OCR via PowerShell WinRT APIs (a script file, the image path as its argument)."""
    folder = _scratch_folder()
    tmp_img = os.path.join(folder, "image.png")
    tmp_ps1 = os.path.join(folder, "ocr.ps1")
    Path(tmp_img).write_bytes(img_bytes)
    ps_script = _WINDOWS_OCR_SCRIPT
    Path(tmp_ps1).write_text(ps_script, encoding="utf-8")

    try:
        code, out, err = await run_command(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", tmp_ps1, tmp_img],
            timeout=15,
        )
        if code == 0 and out.strip():
            return out.strip()
        # If exit code is 0 but no output, might be empty screen
        if code == 0:
            return ""
        raise RuntimeError(f"Windows OCR failed (exit {code}): {err.strip()}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ──────────────────────────────────────────────────────────────────────
#  macOS native OCR (Vision framework)
# ──────────────────────────────────────────────────────────────────────


# Without pyobjc, Vision runs in a small Swift helper. Interpreting the script with `swift` compiled it on every
# read: CI on e51aead timed out at 20 s while the in-process route took 3.3 s. The helper is compiled once with
# `swiftc` (a cold compile can take a minute or more on a slow Mac, hence its own limit) and kept; each read then
# runs the compiled helper within SWIFT_OCR_RUN_TIMEOUT.
#
# The compile never holds a read: the read that finds no helper starts it in a background thread and goes on to the
# next engine (tesseract) with a message that a one-time preparation is under way; later reads use the helper once
# it exists. One compile at a time per process (Live's screen read and a request's read can come together), and a
# compile that failed or ran out of time is remembered for the life of the process, so Live's repeated reads do not
# each start another: a restart or a repair tries again.
SWIFT_OCR_SOURCE = """
import Vision
import AppKit

let imgPath = CommandLine.arguments[1]
guard let image = NSImage(contentsOfFile: imgPath),
      let cgImage = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    fputs("Failed to load image", stderr)
    exit(1)
}

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = true

let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
try handler.perform([request])

guard let observations = request.results else {
    exit(0)
}

for observation in observations {
    if let candidate = observation.topCandidates(1).first {
        print(candidate.string)
    }
}
"""
SWIFT_OCR_COMPILE_TIMEOUT = 180
SWIFT_OCR_RUN_TIMEOUT = 20
SWIFT_OCR_NEEDS = (
    "Reading the screen on this Mac needs the macos extra (pip install 'pilot-daemon[macos]': in process, no "
    "developer tools) or the Xcode command-line tools for the swift route (xcode-select --install)."
)
SWIFT_OCR_PREPARING = (
    "macOS text recognition is being prepared, a one-time step that can take a minute or two; until it is ready "
    "Heliox reads the screen another way. Installing the macos extra (pip install 'pilot-daemon[macos]') avoids it."
)


class _SwiftHelperState:
    """The background compile of the Vision helper, for the life of the daemon process."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.failed = ""  # why the compile failed; remembered until the process restarts


_swift_state = _SwiftHelperState()


def _swift_helper_dir() -> Path:
    # Setup's own tools folder: an app part, rebuilt on demand and removed with the app's files (uninstall.rs).
    from pilot.config import SETUP_DIR

    return SETUP_DIR / "tools" / "vision-ocr"


def _swift_helper_path() -> Path:
    import hashlib

    return _swift_helper_dir() / f"vision-ocr-{hashlib.sha256(SWIFT_OCR_SOURCE.encode()).hexdigest()[:12]}"


def _compile_swift_helper(source: Path, output: Path) -> tuple[int, str]:
    """Run swiftc; (exit code, error text). A time-out is exit code -1 with "timed out" in the text."""
    try:
        done = subprocess.run(
            ["swiftc", "-O", str(source), "-o", str(output)],
            capture_output=True,
            text=True,
            timeout=SWIFT_OCR_COMPILE_TIMEOUT,
            check=False,
        )
        return done.returncode, done.stderr or done.stdout
    except subprocess.TimeoutExpired:
        return -1, "timed out"
    except OSError as error:
        return -1, str(error)


def _build_swift_helper(helper: Path) -> None:
    """Compile the helper into a file of its own and move it into place; on failure, remember why."""
    folder = helper.parent
    source = output = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(folder, 0o700)
        handle, source_name = tempfile.mkstemp(prefix="vision-ocr-", suffix=".swift", dir=folder)
        os.close(handle)
        source = Path(source_name)
        source.write_text(SWIFT_OCR_SOURCE, encoding="utf-8")
        output = source.with_suffix(".part")
        code, error = _compile_swift_helper(source, output)
        if code == 0 and output.exists():
            os.replace(output, helper)
            logger.info("macOS text recognition helper compiled: %s", helper)
            return
        if "timed out" in (error or "").casefold():
            _swift_state.failed = (
                f"Preparing macOS text recognition took longer than {SWIFT_OCR_COMPILE_TIMEOUT} s, so Heliox stopped "
                f"it; restart Heliox to try again. {SWIFT_OCR_NEEDS}"
            )
        else:
            detail = (error or "").strip().splitlines()[-1][:200] if (error or "").strip() else f"exit {code}"
            _swift_state.failed = f"macOS text recognition could not be prepared ({detail}). {SWIFT_OCR_NEEDS}"
        logger.warning("%s", _swift_state.failed)
    except Exception as error:
        _swift_state.failed = f"macOS text recognition could not be prepared ({error}). {SWIFT_OCR_NEEDS}"
        logger.warning("%s", _swift_state.failed)
    finally:
        for leftover in (source, output):
            if leftover is not None:
                try:
                    leftover.unlink()
                except OSError:
                    pass


def _swift_ocr_helper() -> Path:
    """The compiled Vision helper. When it is not there yet, start compiling it in the background (once) and raise,
    so this read goes on to the next engine; raise the remembered reason when an earlier compile failed."""
    helper = _swift_helper_path()
    if helper.exists():
        return helper
    with _swift_state.lock:
        if helper.exists():
            return helper
        if _swift_state.failed:
            raise RuntimeError(_swift_state.failed)
        if not shutil.which("swiftc"):
            _swift_state.failed = SWIFT_OCR_NEEDS
            raise RuntimeError(SWIFT_OCR_NEEDS)
        if _swift_state.thread is None or not _swift_state.thread.is_alive():
            _swift_state.thread = threading.Thread(
                target=_build_swift_helper, args=(helper,), name="heliox-vision-helper", daemon=True
            )
            _swift_state.thread.start()
            logger.info("Preparing macOS text recognition: compiling its helper once, in the background")
    raise RuntimeError(SWIFT_OCR_PREPARING)


async def _ocr_macos_native(img_bytes: bytes) -> str:
    """Use macOS Vision framework for OCR (macOS 10.15+).

    In process through pyobjc when the ``macos`` extra is installed (no developer tools needed); otherwise a small
    Swift helper, compiled once with ``swiftc`` (the Xcode command-line tools) in the background and kept in
    Heliox's tools folder. Until it is ready, this raises so the caller goes on to the next engine.
    """
    try:
        from pilot.system.macos_vision_ocr import recognize_text

        return await asyncio.to_thread(recognize_text, img_bytes)
    except ImportError:
        logger.debug("pyobjc Vision not installed; using the swift route")

    helper = _swift_ocr_helper()
    folder = _scratch_folder()
    tmp_img = os.path.join(folder, "image.png")
    Path(tmp_img).write_bytes(img_bytes)
    try:
        code, out, err = await run_command([str(helper), tmp_img], timeout=SWIFT_OCR_RUN_TIMEOUT)
        if code == 0:
            return out.strip()
        raise RuntimeError(f"macOS Vision OCR failed: {(err or '').strip()[:200]}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ──────────────────────────────────────────────────────────────────────
#  Tesseract CLI (cross-platform, no Python wrapper)
# ──────────────────────────────────────────────────────────────────────


async def _ocr_tesseract_cli(img_bytes: bytes, language: str) -> str:
    """Use tesseract binary directly without pytesseract wrapper."""
    # Check if tesseract is installed
    tesseract_bin = shutil.which("tesseract")
    if not tesseract_bin:
        raise RuntimeError("tesseract binary not found in PATH")

    folder = _scratch_folder()
    tmp_img = os.path.join(folder, "image.png")
    tmp_out = os.path.join(folder, "text")
    Path(tmp_img).write_bytes(img_bytes)

    try:
        code, out, err = await run_command(
            [tesseract_bin, tmp_img, tmp_out, "-l", language],
            timeout=30,
        )
        result_file = Path(f"{tmp_out}.txt")
        if result_file.exists():
            text = result_file.read_text(encoding="utf-8", errors="replace")
            return text.strip()
        if code != 0:
            raise RuntimeError(f"tesseract failed (exit {code}): {err.strip()}")
        return ""
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ──────────────────────────────────────────────────────────────────────
#  EasyOCR
# ──────────────────────────────────────────────────────────────────────


def _easyocr_reader(easyocr_module, lang_code: str, *, gpu: bool = False):
    """Return a cached EasyOCR reader.

    Screen OCR runs on CPU by default. A GPU reader keeps the CUDA context,
    weights and the torch caching allocator (about 3.3 GB on a 1920x1080 screen
    measured 2026-11-10) for the life of the daemon, which keeps the local
    review model from loading on an 8 GB card. Callers that ask for ``gpu=True``
    get a separate reader and must call ``_release_easyocr_gpu_cache`` after use.
    """
    cache_key = f"_easyocr_reader_{lang_code}_{'gpu' if gpu else 'cpu'}"
    reader = getattr(_ocr_easyocr, cache_key, None)
    if reader is None:
        if gpu:
            try:
                reader = easyocr_module.Reader([lang_code], gpu=True, verbose=False)
            except Exception:
                reader = easyocr_module.Reader([lang_code], gpu=False, verbose=False)
        else:
            reader = easyocr_module.Reader([lang_code], gpu=False, verbose=False)
        setattr(_ocr_easyocr, cache_key, reader)
    return reader


def _release_easyocr_gpu_cache() -> None:
    """Hand torch's cached GPU blocks back to the driver after an on-demand GPU read."""
    torch = sys.modules.get("torch")
    if torch is None:
        return
    try:
        if torch.cuda.is_initialized():
            torch.cuda.empty_cache()
    except Exception:
        logger.debug("Could not release EasyOCR GPU cache", exc_info=True)


EASYOCR_GPU_BYTES = 3 * 1024**3  # weights, CUDA context and torch's cache for a 1920x1080 read (10 Nov 2026)


def _easyocr_read(easyocr_module, image) -> list:
    """One on-demand EasyOCR read: on the GPU only when the GPU arbiter allows it, otherwise on the CPU.

    The GPU path runs inside the daemon process, so it is taken only when the card is cool, has room, is not held
    by another Heliox process and has not been switched off for the session; it holds the GPU lease for the read
    and drops the GPU reader afterwards. A CUDA error is counted as a GPU fault and the read is repeated on the CPU.
    """
    from pilot.system.gpu_arbiter import GpuLease, Needs, arbiter

    lease = None
    try:
        from pilot.system import gpu_paths

        # A CPU build of PyTorch never reads on the card: then a card held by the voice is not wanted here.
        needs = Needs(gpu_bytes=EASYOCR_GPU_BYTES, default_device_only=True)
        if arbiter().check("ocr", needs, would_use=gpu_paths.torch_build() != "cpu").use_gpu:
            candidate = GpuLease()
            if candidate.try_acquire("ocr"):
                lease = candidate
    except Exception:
        logger.debug("GPU check for EasyOCR failed; reading on the CPU", exc_info=True)
    if lease is None:
        return _easyocr_reader(easyocr_module, "en", gpu=False).readtext(image)
    try:
        return _easyocr_reader(easyocr_module, "en", gpu=True).readtext(image)
    except RuntimeError as error:
        if "cuda" not in str(error).lower():
            raise
        arbiter().record_fault("ocr", str(error)[:300])
        logger.warning("EasyOCR failed on the GPU; reading on the CPU: %s", str(error)[:200])
        return _easyocr_reader(easyocr_module, "en", gpu=False).readtext(image)
    finally:
        # Keep no GPU reader between reads: its weights would hold graphics memory for the daemon's lifetime.
        for name in [
            name for name in vars(_ocr_easyocr) if name.startswith("_easyocr_reader_") and name.endswith("_gpu")
        ]:
            delattr(_ocr_easyocr, name)
        _release_easyocr_gpu_cache()
        lease.release()


async def _ocr_easyocr(img_bytes: bytes, language: str) -> str:
    from io import BytesIO

    import easyocr
    import numpy as np
    from PIL import Image

    # Map common language codes to easyocr format
    lang_map = {
        "eng": "en",
        "fra": "fr",
        "deu": "de",
        "spa": "es",
        "ita": "it",
        "por": "pt",
        "rus": "ru",
        "jpn": "ja",
        "kor": "ko",
        "chi_sim": "ch_sim",
    }
    lang_code = lang_map.get(language, language[:2] if len(language) >= 2 else "en")

    def _do():
        # CPU only: screen_ocr also serves periodic supervision checks.
        reader = _easyocr_reader(easyocr, lang_code, gpu=False)
        img = Image.open(BytesIO(img_bytes))
        results = reader.readtext(np.array(img))
        lines = [text for (_, text, conf) in results if conf > 0.3]
        return "\n".join(lines)

    return await asyncio.to_thread(_do)


# ──────────────────────────────────────────────────────────────────────
#  pytesseract (Python wrapper)
# ──────────────────────────────────────────────────────────────────────


async def _ocr_pytesseract(img_bytes: bytes, language: str) -> str:
    from io import BytesIO

    import pytesseract
    from PIL import Image

    def _do():
        img = Image.open(BytesIO(img_bytes))
        return pytesseract.image_to_string(img, lang=language)

    return await asyncio.to_thread(_do)


# ──────────────────────────────────────────────────────────────────────
#  screen_find_text
# ──────────────────────────────────────────────────────────────────────


async def screen_find_text(
    target_text: str,
    region: tuple[int, int, int, int] | None = None,
) -> str:
    """Find specific text on screen and return its approximate location."""
    img_bytes = await _capture_screenshot_bytes(region)

    try:
        from io import BytesIO

        import easyocr
        import numpy as np
        from PIL import Image

        def _do():
            # On-demand tool: the GPU only when the arbiter allows it (see _easyocr_read), otherwise the CPU.
            results = _easyocr_read(easyocr, np.array(Image.open(BytesIO(img_bytes))))
            matches = []
            for bbox, text, conf in results:
                if target_text.lower() in text.lower():
                    cx = int(sum(p[0] for p in bbox) / 4)
                    cy = int(sum(p[1] for p in bbox) / 4)
                    matches.append(
                        {
                            "text": text,
                            "center": (cx, cy),
                            "confidence": round(conf, 3),
                            "bbox": [[int(p[0]), int(p[1])] for p in bbox],
                        }
                    )
            return matches

        matches = await asyncio.to_thread(_do)
        if not matches:
            return f"Text '{target_text}' not found on screen"
        return json.dumps({"matches": matches, "count": len(matches)}, indent=2)

    except ImportError:
        pass

    # Fallback: use OCR and search in text
    try:
        all_text = await screen_ocr(region)
        if target_text.lower() in all_text.lower():
            return json.dumps(
                {
                    "found": True,
                    "text": target_text,
                    "note": "Text found in OCR output but exact coordinates unavailable without easyocr",
                    "context": all_text[:500],
                },
                indent=2,
            )
        return f"Text '{target_text}' not found on screen"
    except Exception as e:
        return f"Text search failed: {e}"


# ──────────────────────────────────────────────────────────────────────
#  screen_analyze (vision LLM)
# ──────────────────────────────────────────────────────────────────────


async def _bounded_cloud_vision(
    provider: str,
    api_key: str,
    b64_image: str,
    prompt: str,
    configured_model: str | None,
) -> str | None:
    """Run one configured vision provider under the interactive latency cap."""
    calls = {
        "gemini": _gemini_vision,
        "openai": _openai_vision,
        "claude": _claude_vision,
    }
    call = calls.get(provider)
    if call is None:
        return None
    return await bounded(
        call(api_key, b64_image, prompt, configured_model),
        timeout=VISION_CLOUD_TIMEOUT_SECONDS,
    )


async def _bounded_local_vision(b64_image: str, prompt: str) -> str | None:
    """Use only an installed local vision model under a small time budget."""
    ollama_url = PilotConfig.load().model.ollama_base_url or "http://127.0.0.1:11434"

    async def _run() -> str | None:
        async with create_httpx_client(PilotConfig.load(), timeout=VISION_LOCAL_TIMEOUT_SECONDS) as client:
            tags = await client.get(f"{ollama_url}/api/tags")
            if tags.status_code != 200:
                return None
            installed = {
                str(item.get("name", "")).split(":", 1)[0]
                for item in tags.json().get("models", [])
                if isinstance(item, dict)
            }
            for model_name in ("llava:7b", "llava", "bakllava", "moondream"):
                if model_name.split(":", 1)[0] not in installed:
                    continue
                response = await client.post(
                    f"{ollama_url}/api/generate",
                    json={"model": model_name, "prompt": prompt, "images": [b64_image], "stream": False},
                )
                if response.status_code == 200:
                    return response.json().get("response", "No response")
        return None

    try:
        return await bounded(_run(), timeout=VISION_LOCAL_TIMEOUT_SECONDS)
    except (TimeoutError, OSError):
        return None


async def _foreground_screen_fallback(detail: str) -> str:
    """Return a truthful local observation when semantic vision is unavailable."""
    try:
        from pilot.agents.screen_vision import _get_active_window

        app, title = await bounded(
            asyncio.to_thread(_get_active_window),
            timeout=VISION_FOREGROUND_TIMEOUT_SECONDS,
        )
    except Exception:
        app, title = "", ""

    from pilot.live.focused_text_policy import title_for_an_answer

    title = title_for_an_answer(app, title)
    explanation = detail or "No configured vision provider returned a result"
    if app or title:
        return (
            f"[Semantic screen analysis unavailable: {explanation}.]\n"
            f"Verified foreground application: {app or 'Unknown application'}"
            f"{f' — {title}' if title else ''}.\n"
            "I did not infer the image contents."
        )
    return f"[Screen analysis unavailable: {explanation}. No foreground-window metadata or OCR result was available.]"


async def screen_analyze(
    prompt: str = "Describe what you see on the screen",
    region: tuple[int, int, int, int] | None = None,
) -> str:
    """Analyze the screen using a vision-capable LLM.

    Cloud and installed local vision race under one interactive deadline, then
    a bounded OCR fallback provides a useful result instead of an open-ended
    provider cascade.
    """
    img_bytes = await _capture_screenshot_bytes(region, max_dimension=VISION_MAX_DIMENSION)
    b64_image = base64.b64encode(img_bytes).decode("utf-8")

    cloud_errors: list[str] = []
    vision_tasks: list[asyncio.Task[str | None]] = [asyncio.create_task(_bounded_local_vision(b64_image, prompt))]

    try:
        from pilot.security.vault import KeyVault

        config = PilotConfig.load()
        if config.model.provider == "cloud" and config.model.cloud_provider:
            vault = KeyVault(config)
            api_key = await vault.get_key(config.model.cloud_provider)
            if api_key:
                provider = config.model.cloud_provider

                if provider not in {"gemini", "openai", "claude"}:
                    cloud_errors.append(f"Unsupported cloud provider for vision: {provider}")
                else:
                    vision_tasks.append(
                        asyncio.create_task(
                            _bounded_cloud_vision(
                                provider,
                                api_key,
                                b64_image,
                                prompt,
                                config.model.cloud_model,
                            )
                        )
                    )
            else:
                cloud_errors.append(f"No API key stored for {config.model.cloud_provider}")
    except Exception as e:
        cloud_errors.append(f"Cloud vision init error: {e}")
        logger.warning("Cloud vision exception: %s", e)

    try:
        for completed in asyncio.as_completed(vision_tasks, timeout=VISION_CLOUD_TIMEOUT_SECONDS):
            try:
                result = await completed
            except (TimeoutError, OSError):
                continue
            except Exception as exc:
                cloud_errors.append(f"Vision provider failed: {exc}")
                continue
            if result:
                return result
    except TimeoutError:
        cloud_errors.append(f"Vision providers exceeded the {VISION_CLOUD_TIMEOUT_SECONDS:g}s latency cap")
    finally:
        for pending in vision_tasks:
            if not pending.done():
                pending.cancel()
        await asyncio.gather(*vision_tasks, return_exceptions=True)

    try:
        ocr_text = await bounded(screen_ocr(region), timeout=VISION_OCR_TIMEOUT_SECONDS)
        if ocr_text and not ocr_text.startswith("[OCR unavailable"):
            return f"[Vision model not available — falling back to OCR]\nScreen text content:\n{ocr_text[:2000]}"
    except (TimeoutError, OSError):
        pass

    detail = "; ".join(cloud_errors) if cloud_errors else "No cloud provider configured"
    return await _foreground_screen_fallback(detail)


async def _gemini_vision(api_key: str, b64_image: str, prompt: str, configured_model: str | None = None) -> str | None:
    """Call Gemini Vision API with model fallback and retry on 503/429."""
    models_to_try = []
    primary = configured_model or "gemini-2.5-flash"
    models_to_try.append(primary)
    # Add fallbacks that are different from the primary
    for fallback in ["gemini-2.5-flash", "gemini-2.0-flash"]:
        if fallback not in models_to_try:
            models_to_try.append(fallback)

    base_url = "https://generativelanguage.googleapis.com/v1beta"
    try:
        from pilot.models.cloud import PROVIDER_ENDPOINTS

        base_url = PROVIDER_ENDPOINTS.get("gemini", base_url)
    except Exception:
        pass

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {"inlineData": {"mimeType": "image/png", "data": b64_image}},
                ]
            }
        ],
        "generationConfig": {"temperature": 0.1},
    }

    async with create_httpx_client(PilotConfig.load(), timeout=90) as client:
        for model_name in models_to_try:
            endpoint = f"{base_url}/models/{model_name}:generateContent?key={api_key}"
            # Retry up to 2 times on transient errors (503, 429)
            for attempt in range(3):
                try:
                    resp = await client.post(endpoint, json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        candidates = data.get("candidates", [])
                        if candidates:
                            parts = candidates[0].get("content", {}).get("parts", [])
                            if parts:
                                return parts[0].get("text", "")
                        logger.warning("Gemini returned empty candidates for %s", model_name)
                        break  # Try next model
                    elif resp.status_code in (429, 503):
                        wait = 2.0 * (2**attempt)
                        logger.info(
                            "Gemini %s returned %d, retrying in %.1fs (attempt %d/3)",
                            model_name,
                            resp.status_code,
                            wait,
                            attempt + 1,
                        )
                        await asyncio.sleep(wait)
                        continue
                    else:
                        logger.warning("Gemini %s failed: %d %s", model_name, resp.status_code, resp.text[:150])
                        break  # Try next model
                except Exception as e:
                    logger.warning("Gemini %s request error: %s", model_name, e)
                    break
    return None


async def _openai_vision(api_key: str, b64_image: str, prompt: str, configured_model: str | None = None) -> str | None:
    """Call OpenAI Vision API."""
    model = configured_model or "gpt-4o"
    endpoint = "https://api.openai.com/v1/chat/completions"
    try:
        from pilot.models.cloud import PROVIDER_ENDPOINTS

        endpoint = PROVIDER_ENDPOINTS.get("openai", endpoint)
    except Exception:
        pass

    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_image}"}},
                ],
            }
        ],
        "max_tokens": 1000,
    }

    async with create_httpx_client(PilotConfig.load(), timeout=90) as client:
        for attempt in range(3):
            try:
                resp = await client.post(endpoint, json=payload, headers={"Authorization": f"Bearer {api_key}"})
                if resp.status_code == 200:
                    return resp.json()["choices"][0]["message"]["content"]
                elif resp.status_code in (429, 503):
                    wait = 2.0 * (2**attempt)
                    logger.info("OpenAI returned %d, retrying in %.1fs", resp.status_code, wait)
                    await asyncio.sleep(wait)
                    continue
                else:
                    logger.warning("OpenAI Vision failed: %d %s", resp.status_code, resp.text[:150])
                    return None
            except Exception as e:
                logger.warning("OpenAI request error: %s", e)
                return None
    return None


async def _claude_vision(api_key: str, b64_image: str, prompt: str, configured_model: str | None = None) -> str | None:
    """Call Anthropic Claude Vision API."""
    model = configured_model or "claude-3-5-sonnet-20241022"
    endpoint = "https://api.anthropic.com/v1/messages"
    try:
        from pilot.models.cloud import PROVIDER_ENDPOINTS

        endpoint = PROVIDER_ENDPOINTS.get("claude", endpoint)
    except Exception:
        pass

    payload = {
        "model": model,
        "max_tokens": 1000,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64_image}},
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    }

    async with create_httpx_client(PilotConfig.load(), timeout=90) as client:
        for attempt in range(3):
            try:
                resp = await client.post(
                    endpoint,
                    json=payload,
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                )
                if resp.status_code == 200:
                    return resp.json()["content"][0]["text"]
                elif resp.status_code in (429, 529):
                    wait = 2.0 * (2**attempt)
                    logger.info("Claude returned %d, retrying in %.1fs", resp.status_code, wait)
                    await asyncio.sleep(wait)
                    continue
                else:
                    logger.warning("Claude Vision failed: %d %s", resp.status_code, resp.text[:150])
                    return None
            except Exception as e:
                logger.warning("Claude request error: %s", e)
                return None
    return None


# ──────────────────────────────────────────────────────────────────────
#  screen_element_map
# ──────────────────────────────────────────────────────────────────────


async def screen_element_map(
    region: tuple[int, int, int, int] | None = None,
) -> str:
    """Create a map of interactive elements on screen."""
    img_bytes = await _capture_screenshot_bytes(region)

    try:
        import sys
        from io import BytesIO

        try:
            import easyocr
        except ImportError:
            logger.info("easyocr not installed, auto-installing cross-platform fallback for element mapping...")
            code, out, err = await run_command([sys.executable, "-m", "pip", "install", "easyocr"], timeout=300)
            if code != 0:
                return (
                    f"Install easyocr for element detection: pip install easyocr (Auto-install failed: {err.strip()})"
                )
            import easyocr

        import numpy as np
        from PIL import Image

        def _do():
            # On-demand tool: the GPU only when the arbiter allows it (see _easyocr_read), otherwise the CPU.
            results = _easyocr_read(easyocr, np.array(Image.open(BytesIO(img_bytes))))
            elements = []
            for i, (bbox, text, conf) in enumerate(results):
                if conf < 0.3 or not text.strip():
                    continue
                cx = int(sum(p[0] for p in bbox) / 4)
                cy = int(sum(p[1] for p in bbox) / 4)
                w = int(max(p[0] for p in bbox) - min(p[0] for p in bbox))
                h = int(max(p[1] for p in bbox) - min(p[1] for p in bbox))

                elem_type = "text"
                text_lower = text.lower().strip()
                if text_lower in (
                    "ok",
                    "cancel",
                    "save",
                    "close",
                    "yes",
                    "no",
                    "apply",
                    "submit",
                    "next",
                    "back",
                    "done",
                    "open",
                    "delete",
                    "remove",
                    "install",
                    "run",
                ):
                    elem_type = "button"
                elif w > 100 and h < 30:
                    elem_type = "label"
                elif text_lower.startswith("http") or text_lower.startswith("www"):
                    elem_type = "link"

                elements.append(
                    {
                        "id": i,
                        "type": elem_type,
                        "text": text,
                        "center": {"x": cx, "y": cy},
                        "size": {"w": w, "h": h},
                        "confidence": round(conf, 3),
                    }
                )
            return elements

        elements = await asyncio.to_thread(_do)
        return json.dumps(
            {
                "elements": elements,
                "count": len(elements),
                "note": "Use mouse_click with center coordinates to interact",
            },
            indent=2,
        )

    except ImportError:
        return "Install easyocr for element detection: pip install easyocr"


# ──────────────────────────────────────────────────────────────────────
#  screen_detect_elements — VLM zero-shot element detection
# ──────────────────────────────────────────────────────────────────────

# Structured prompt sent to the VLM.  The model is asked to return ONLY
# a JSON array so we can parse it reliably without post-processing prose.
_DETECT_ELEMENTS_PROMPT = """\
You are a UI element detector. Analyse the screenshot and return a JSON array \
of every interactive element you can see (buttons, links, input fields, \
checkboxes, dropdowns, icons, etc.).

For EACH element output exactly this object:
{
  "label": "<short human-readable name>",
  "type": "<button|input|link|checkbox|dropdown|icon|text|other>",
  "action": "<click|type|select|scroll|other>",
  "bbox": [x, y, width, height],
  "confidence": <0.0-1.0>
}

Rules:
- bbox values are pixel coordinates relative to the top-left of the image.
- Return ONLY the JSON array, no markdown fences, no explanation.
- If you cannot detect any elements return an empty array: []
"""

_DETECT_ELEMENTS_FILTER_PROMPT = """\
You are a UI element detector. Analyse the screenshot and find the element \
that best matches this description: "{description}".

Return a JSON array containing ONLY the matching element(s) in this format:
{{
  "label": "<short human-readable name>",
  "type": "<button|input|link|checkbox|dropdown|icon|text|other>",
  "action": "<click|type|select|scroll|other>",
  "bbox": [x, y, width, height],
  "confidence": <0.0-1.0>
}}

Rules:
- bbox values are pixel coordinates relative to the top-left of the image.
- Return ONLY the JSON array, no markdown fences, no explanation.
- If nothing matches return an empty array: []
"""


async def screen_detect_elements(
    description: str = "",
    region: tuple[int, int, int, int] | None = None,
    max_elements: int = 20,
    action_filter: str = "",
) -> str:
    """Detect interactive UI elements via zero-shot VLM inference.

    Sends a screenshot to the configured vision-capable LLM (Gemini,
    GPT-4o, Claude, or local LLaVA/Ollama) with a structured prompt that
    asks it to return bounding-box coordinates for every interactive element
    it can see — no DOM parsing, no accessibility APIs required.

    Parameters
    ----------
    description:
        Optional natural-language filter, e.g. ``"the login button"``.
        When provided, the VLM is asked to return only matching elements.
    region:
        ``(left, top, width, height)`` crop, or ``None`` for full screen.
    max_elements:
        Maximum number of elements to return (applied after VLM response).
    action_filter:
        ``"click"``, ``"type"``, or ``""`` (all actions).

    Returns
    -------
    str
        JSON string with keys ``elements``, ``count``, ``source``, and
        ``note``.  Each element has ``label``, ``type``, ``action``,
        ``bbox`` ``[x, y, w, h]``, and ``confidence``.
    """
    img_bytes = await _capture_screenshot_bytes(region)
    b64_image = base64.b64encode(img_bytes).decode("utf-8")

    prompt = (
        _DETECT_ELEMENTS_FILTER_PROMPT.format(description=description)
        if description.strip()
        else _DETECT_ELEMENTS_PROMPT
    )

    raw_response: str | None = None
    source = "unknown"

    # ── 1. Cloud VLM (Gemini / OpenAI / Claude) ──────────────────────
    try:
        from pilot.config import PilotConfig
        from pilot.security.vault import KeyVault

        config = PilotConfig.load()
        if config.model.provider == "cloud" and config.model.cloud_provider:
            vault = KeyVault(config)
            api_key = await vault.get_key(config.model.cloud_provider)
            if api_key:
                provider = config.model.cloud_provider
                if provider == "gemini":
                    raw_response = await _gemini_vision(api_key, b64_image, prompt, config.model.cloud_model)
                    source = "gemini"
                elif provider == "openai":
                    raw_response = await _openai_vision(api_key, b64_image, prompt, config.model.cloud_model)
                    source = "openai"
                elif provider == "claude":
                    raw_response = await _claude_vision(api_key, b64_image, prompt, config.model.cloud_model)
                    source = "claude"
    except Exception as exc:
        logger.warning("screen_detect_elements: cloud VLM error: %s", exc)

    # ── 2. Local Ollama vision model ──────────────────────────────────
    if raw_response is None:
        try:
            ollama_url = "http://127.0.0.1:11434"
            try:
                ollama_url = PilotConfig.load().model.ollama_base_url or ollama_url
            except Exception:
                pass

            async with create_httpx_client(PilotConfig.load(), timeout=90) as client:
                for model_name in ["llava:7b", "llava", "bakllava", "moondream"]:
                    try:
                        resp = await client.post(
                            f"{ollama_url}/api/generate",
                            json={
                                "model": model_name,
                                "prompt": prompt,
                                "images": [b64_image],
                                "stream": False,
                            },
                        )
                        if resp.status_code == 200:
                            raw_response = resp.json().get("response", "")
                            source = f"ollama/{model_name}"
                            break
                    except Exception:
                        continue
        except Exception as exc:
            logger.warning("screen_detect_elements: Ollama error: %s", exc)

    # ── 3. Parse VLM response ─────────────────────────────────────────
    if raw_response:
        elements = _parse_element_response(raw_response)
        if elements is not None:
            # Apply filters
            if action_filter:
                elements = [e for e in elements if e.get("action", "") == action_filter]
            elements = elements[:max_elements]
            return json.dumps(
                {
                    "elements": elements,
                    "count": len(elements),
                    "source": source,
                    "note": "Use mouse_click with bbox center coordinates to interact",
                },
                indent=2,
            )
        logger.warning("screen_detect_elements: VLM returned unparseable response, falling back to EasyOCR")

    # ── 4. Fallback: EasyOCR element map ─────────────────────────────
    logger.info("screen_detect_elements: falling back to EasyOCR element map")
    ocr_result = await screen_element_map(region)
    try:
        ocr_data = json.loads(ocr_result)
        # Normalise EasyOCR output to the same schema
        normalised = []
        for el in ocr_data.get("elements", []):
            cx = el.get("center", {}).get("x", 0)
            cy = el.get("center", {}).get("y", 0)
            w = el.get("size", {}).get("w", 0)
            h = el.get("size", {}).get("h", 0)
            normalised.append(
                {
                    "label": el.get("text", ""),
                    "type": el.get("type", "text"),
                    "action": "click" if el.get("type") in ("button", "link") else "type",
                    "bbox": [cx - w // 2, cy - h // 2, w, h],
                    "confidence": el.get("confidence", 0.5),
                }
            )
        if action_filter:
            normalised = [e for e in normalised if e.get("action") == action_filter]
        normalised = normalised[:max_elements]
        return json.dumps(
            {
                "elements": normalised,
                "count": len(normalised),
                "source": "easyocr_fallback",
                "note": "VLM unavailable — coordinates from OCR (less accurate)",
            },
            indent=2,
        )
    except Exception:
        return ocr_result


def _parse_element_response(raw: str) -> list[dict] | None:
    """Extract and validate a JSON element array from a VLM response.

    The VLM is instructed to return only JSON, but may wrap it in markdown
    fences, add conversational prefixes, or include square brackets in prose
    (e.g. ``"Checking [window title]: [...]"``).  A simple ``find("[")``
    would match those incidental brackets and produce invalid JSON.

    This function uses a regex to find the first ``[`` that is immediately
    followed by ``{`` or whitespace+``{`` — i.e. the start of a JSON array
    of objects — which is far more robust against conversational noise.

    Returns ``None`` if the response cannot be parsed into a valid list.
    """
    import re as _re

    text = raw.strip()

    # Strip markdown code fences if present
    if text.startswith("```"):
        lines = text.splitlines()
        inner = [ln for ln in lines if not ln.startswith("```")]
        text = "\n".join(inner).strip()

    # Find the first '[' that starts a JSON array of objects: '[' followed
    # (with optional whitespace) by '{' or ']' (empty array).
    # This skips incidental brackets like "[window title]" in prose.
    array_start = _re.search(r"\[\s*(\{|\])", text)
    if array_start is None:
        return None

    start = array_start.start()
    # Find the matching closing ']' by scanning from the end
    end = text.rfind("]", start)
    if end == -1 or end <= start:
        return None

    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None

    if not isinstance(data, list):
        return None

    validated: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        bbox = item.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4:
            continue
        try:
            bbox = [int(v) for v in bbox]
        except (TypeError, ValueError):
            continue
        validated.append(
            {
                "label": str(item.get("label", "")),
                "type": str(item.get("type", "other")),
                "action": str(item.get("action", "click")),
                "bbox": bbox,
                "confidence": float(item.get("confidence", 0.5)),
            }
        )

    return validated
