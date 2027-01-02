import subprocess
import sys

result = subprocess.run(
    [sys.argv[1], 'exec', '--help'],
    capture_output=True,
    text=True,
    timeout=10,
)
assert result.returncode == 0, result
assert 'term-llm exec "disk usage" --print-only' in result.stdout, result.stdout
assert 'term-llm exec "disk usage" -p ' not in result.stdout, result.stdout
