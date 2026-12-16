"""
Windows setup and launch helper.
Called by START (Windows).bat after Python is located.
"""
import os
import sys
import subprocess
import time
import urllib.request
import urllib.error

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VENV_DIR = os.path.join(BASE_DIR, ".venv")
VENV_PY  = os.path.join(VENV_DIR, "Scripts", "python.exe")
VENV_PIP = os.path.join(VENV_DIR, "Scripts", "pip.exe")
APP_PY   = os.path.join(BASE_DIR, "app.py")

# Background removal now uses the remove.bg API (no native DLLs needed).
# No rembg or onnxruntime required.
PACKAGES = [
    "flask",
    "pymupdf",
    "pillow",
    "python-barcode",
    "numpy",
]


def run(cmd, **kwargs):
    return subprocess.run(cmd, **kwargs)





def all_packages_ok():
    """Return True if all required packages import cleanly."""
    result = run(
        [VENV_PY, "-c",
         "import flask, fitz, PIL, barcode, numpy"],
        capture_output=True
    )
    return result.returncode == 0


def find_free_port():
    import socket
    for port in range(5050, 5055):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 5050


def wait_for_flask(port, timeout=30):
    url = f"http://127.0.0.1:{port}"
    for _ in range(timeout):
        try:
            urllib.request.urlopen(url, timeout=1)
            return True
        except Exception:
            time.sleep(1)
    return False


def main():
    os.chdir(BASE_DIR)

    # Rebuild venv if broken
    if os.path.exists(VENV_PY):
        if run([VENV_PY, "-c", "import sys"], capture_output=True).returncode != 0:
            print(" App environment broken (folder may have moved). Rebuilding...")
            import shutil
            shutil.rmtree(VENV_DIR, ignore_errors=True)

    # Create venv if it doesn't exist
    if not os.path.exists(VENV_PY):
        print(" Setting up app environment (one-time, takes ~1 minute)...")
        if run([sys.executable, "-m", "venv", VENV_DIR]).returncode != 0:
            print(" ERROR: Could not create app environment.")
            return 1

    # Install packages if anything is missing
    if not all_packages_ok():
        print(" Installing required packages (this can take 5-10 minutes)...")
        print(" You will see download progress below — please wait...")
        print()
        result = run(
            [VENV_PIP, "install", "--disable-pip-version-check"] + PACKAGES
        )
        if result.returncode != 0:
            print()
            print(" ERROR: Package installation failed.")
            print(" Please check your internet connection and try again.")
            return 1


        print()
        print(" Setup complete!")
        print()

    # Find a free port
    port = find_free_port()
    os.environ["BADGE_PORT"] = str(port)
    print(f" Starting app on port {port}...")
    print()

    # Start Flask
    proc = subprocess.Popen([VENV_PY, APP_PY])

    # Wait for Flask, then open browser
    if wait_for_flask(port):
        os.startfile(f"http://localhost:{port}")
    else:
        print(f" App may not have started. Try http://localhost:{port} manually.")

    print(f" Badge Generator is running at http://localhost:{port}")
    print(" Close this window to stop the app.")
    print()

    try:
        proc.wait()
    except KeyboardInterrupt:
        print()
        print(" Shutting down...")
        proc.terminate()

    return 0


if __name__ == "__main__":
    sys.exit(main())
