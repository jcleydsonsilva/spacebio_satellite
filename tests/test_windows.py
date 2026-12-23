"""The program must start where macOS's and Linux's own modules do not exist (Windows): 0.6.0 and 0.7.0 did not."""
import subprocess
import sys
from pathlib import Path

SRC = str(Path(__file__).resolve().parent.parent / "src")
AS_WINDOWS = """
import sys
UNIX = ("resource", "fcntl", "pwd", "grp", "termios")
class Missing:
    def find_spec(self, name, path=None, target=None):
        if name in UNIX:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
for name in UNIX:
    sys.modules.pop(name, None)
sys.meta_path.insert(0, Missing())
sys.path.insert(0, sys.argv.pop(1))
from spacebio_satellite import cli, unix
used = unix.resource.getrusage(unix.resource.RUSAGE_CHILDREN)
assert (used.ru_utime, used.ru_stime) == (0.0, 0.0) and "resource" not in sys.modules
sys.exit(cli.main(sys.argv[1:]))
"""


def test_the_program_starts_without_the_modules_windows_does_not_have():
    done = subprocess.run([sys.executable, "-c", AS_WINDOWS, SRC, "version"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-500:]
    assert "spacebio-satellite" in done.stdout


def test_an_analysis_is_refused_on_windows_with_the_reason(logged_in, monkeypatch, capsys):
    from spacebio_satellite import cli, toolbox

    monkeypatch.setattr(toolbox.platform, "system", lambda: "Windows")
    monkeypatch.setattr(toolbox.platform, "machine", lambda: "AMD64")
    for option in ("--raw-reads", "--amplicon", "--metagenome", "--kraken", "--isolates", "--assemble", "--chipseq", "--methylation", "--mirna", "--proteomics", "--metabolomics", "--single-cell"):
        assert cli.main(["run", "--once", option]) == 2, option
        assert "WSL" in capsys.readouterr().err, option
    assert cli.main(["run", "--once"]) == 0
