#!/usr/bin/env bash
# bash alterner.sh VENV REPETITIONS REFERENCE CANDIDAT [ESSAI] > mesures.jsonl
set -eu
harness=$(cd -- "$(dirname -- "$0")" && pwd)
venv=$(realpath -- "$1")
reps=$2
shift 2
trees=("$@")
tags=(reference candidat essai)
if ((reps < 5 || ${#trees[@]} < 2 || ${#trees[@]} > 3)); then exit 2; fi
sequence2=(0 1 1 0)
# Each tree occupies each order position twice per complete six-run block.
sequence3=(0 1 2 1 2 0 2 0 1 2 1 0 1 0 2 0 2 1)
if ((${#trees[@]} == 2)); then order=("${sequence2[@]}"); else order=("${sequence3[@]}"); fi
for ((r=0; r<reps; r++)); do
  for ((offset=0; offset<${#trees[@]}; offset++)); do
    idx=${order[$(((r*${#trees[@]}+offset)%${#order[@]}))]}
    bash "$harness/isole.sh" "${trees[$idx]}" "$venv" .venv/bin/python /bench/banc.py "${tags[$idx]}" "$r"
  done
done
