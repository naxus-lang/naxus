"""Build the supplied M24 application with only its required native units."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from split_build import runtime_links

parser = argparse.ArgumentParser()
parser.add_argument('entry', type=Path)
parser.add_argument('-o', type=Path, required=True)
parser.add_argument('--compiler', default='target/debug/naxus')
parser.add_argument('--sanitize', action='store_true')
args = parser.parse_args()
args.o.parent.mkdir(parents=True, exist_ok=True)
with TemporaryDirectory() as tmp:
    ir = Path(tmp) / 'app.ll'
    subprocess.run([args.compiler, 'compile', args.entry, '-o', ir], check=True)
    if args.sanitize:
        ir.write_text(''.join(line.replace('{\n', 'sanitize_address {\n')
                              if line.startswith('define ') else line
                              for line in ir.read_text().splitlines(True)))
    flags = ['-O1', '-g', '-fsanitize=address,undefined'] if args.sanitize else ['-O2']
    cc = os.environ.get('CC')
    # xcrun sets SDKROOT for clang. Resolving only the binary misses Xcode's SDK.
    compiler = [cc or 'clang']
    if not cc and sys.platform == 'darwin':
        compiler = ['xcrun', '--sdk', 'macosx', 'clang']
    subprocess.run([*compiler, *flags, ir, *runtime_links([ir]), '-o', args.o], check=True)
