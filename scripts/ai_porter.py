import os
import sys
import argparse
import subprocess
import urllib.request
import json

def run_cmd(cmd, cwd=None):
    print(f"[CMD] {cmd}")
    res = subprocess.run(cmd, shell=True, cwd=cwd, text=True, capture_output=True)
    if res.stdout:
        print(res.stdout[-2000:])
    if res.stderr:
        print(res.stderr[-2000:], file=sys.stderr)
    return res.returncode, res.stdout, res.stderr

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-type", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--graphics", default="Auto-Detect")
    parser.add_argument("--touch", default="FPS Shooter")
    parser.add_argument("--gyro", default="true")
    args = parser.parse_args()

    os.makedirs("workspace", exist_ok=True)
    os.makedirs("output", exist_ok=True)

    if args.source_type == "url":
        print(f"Cloning {args.source}...")
        run_cmd(f"git clone --depth 1 --recursive {args.source} workspace/game_src")
    else:
        print(f"Extracting {args.source}...")
        run_cmd(f"unzip -q {args.source} -d workspace/game_src")

    print(f"Prepared workspace for {args.name} ({args.package})")

if __name__ == "__main__":
    main()
