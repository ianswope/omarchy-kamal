#!/usr/bin/python3 -I
"""Deployment inputs the fingerprint cannot cover are refused.

The env-file cases are also run through bash, which is what will source the
file: whatever the reader accepts must define exactly the names bash defines.
"""
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent

with tempfile.TemporaryDirectory(prefix="kamal-inputs-") as work:
    work = Path(work)
    target = work / "file"

    def read(verb, text):
        target.write_text(text)
        return json.loads(subprocess.run(["/usr/bin/python3", "-I", str(ROOT / "bin/kamal-read"), verb, str(target)],
                                         capture_output=True, text=True, timeout=10).stdout)

    plain = {
        "bare": "A=1\nexport B=two\n",
        "quotes": "A='x $(y) `z`'\nB=\"a b # c\"\nC=x'y'\"z\"\n",
        "multi-line key": "KEY='-----BEGIN\nMII;&|$(x)\n-----END'\nB=1\n",
        "comments": "# source nothing\nA=1 # . other\n  \n\tB=a#b\n",
        "references": "A=1\nB=$A\nC=\"x${A}y\"\nexport D=${B}/z\n",
        "escapes": 'A=a\\ b\nB="q\\"\\$(x)\\`"\nC=\\$x\n',
        "continuation": "A=1\\\n2\nexport B=3 \\\n C=4\n",
        "exports": "A=1\nexport A\nexport B=2 C=3\nset -a\nD=4\nset +a\n",
        "separators": "A=1; B=2;\nC=\nD=''\n",
        "lone dollar": 'A="cost $"\nB="$ 5"\n',
        "urls": "A=https://u:p@h/x?y=1\nB=a=b==\nC=~/x\nD=*.txt\n",
        "no newline": "A=1",
        "two": "A=1 B=2\n",
    }
    for label, text in plain.items():
        answer = read("env-names", text)
        assert answer["ok"], (label, answer)
        # Names bash itself ends up with, from an empty start.
        script = 'compgen -v | sort >"$2.before"; . "$1"; compgen -v | sort >"$2.after"'
        subprocess.run(["/usr/bin/env", "-i", "/usr/bin/bash", "--norc", "-c", script, "x", str(target), str(work / "v")], check=True)
        names = {n for n in (work / "v.after").read_text().split()} - set((work / "v.before").read_text().split())
        assert set(answer["defined"]) == names - {"_", "PIPESTATUS"}, (label, answer["defined"], names)
    print("ok - plain env files are accepted and define what bash says they define")

    planted = work / "planted"
    sourced = work / "other.env"
    sourced.write_text(f"touch {planted}\n")
    dynamic = {
        "source": f"source {sourced}\n", "dot": f". {sourced}\n", "after a value": f"A=1; . {sourced}\n",
        "prefix assignment": f"A=1 . {sourced}\n", "test": f"[ -f {sourced} ] && . {sourced}\n",
        "substitution": f"A=$(. {sourced})\n", "quoted substitution": f'A="x$(. {sourced})"\n',
        "backtick": f"A=`. {sourced}`\n", "quoted backtick": f'A="`. {sourced}`"\n',
        "process substitution": f"A=<(. {sourced})\n", "and": f"A=1&& . {sourced}\n", "pipe": f"A=1|. {sourced}\n",
        "background": f"A=1& . {sourced}\n", "eval": f"eval '. {sourced}'\n", "function": f"f() {{ . {sourced}; }}; f\n",
        "array": f"A=($(. {sourced}))\n", "subscript": f"A[$(. {sourced})]=1\n", "append": f"A+=$(. {sourced})\n",
        "default": f"A=${{B:-$(. {sourced})}}\n", "quoted default": f'A="${{B:-$(. {sourced})}}"\n',
        "arithmetic": f"A=$((B[$(. {sourced})]))\n", "after quoted newline": f"A='x\n'; . {sourced}\n",
        "exported prefix": f"export A=1; . {sourced}\n", "closed quote": f"A='x'\n. {sourced}\nB='y'\n",
        "continuation": f"A=1 \\\n. {sourced}\n", "comment does not hide": f"A=1 # x\n. {sourced}\n",
        "hash inside a word": f"A=1#\n. {sourced}\n", "ansi quotes": f"A=$'\\''; . {sourced} #'\n",
        "locale quotes": f'A=$"$(. {sourced})"\n', "carriage return": "A=1\n\r\n",
        "set with more": f"set -a; . {sourced}\n", "set other": "set -x\n",
        "inherited": "A=$HOME_ELSEWHERE\n", "inherited quoted": 'A="${NOT_HERE}"\n', "positional": "A=$1\n",
        "export unknown": "export NOT_HERE\n", "loader": f"BASH_ENV={sourced}\n", "ruby loader": "export RUBYOPT=-r/x\n",
        "preload": "LD_PRELOAD=/x.so\n", "unclosed": "A='x\n", "unclosed double": 'A="x\n', "command": "true\n", "nul": "A=1\0\n",
    }
    for label, text in dynamic.items():
        answer = read("env-names", text)
        assert not answer["ok"] and "is not a plain NAME=value" in answer["error"], (label, answer)
        assert "other.env" not in answer["error"]
    assert "line 3 " in read("env-names", "A=1\nB='2'\n. x\n")["error"]
    # The fixture is a real attack: bash does run it.
    target.write_text(dynamic["quoted default"])
    subprocess.run(["/usr/bin/bash", "-c", '. "$1"', "x", str(target)], check=True)
    assert planted.exists()
    print("ok - an env file that loads, runs or inherits anything is refused, by line and without its content")

    for text in ("K=$(cat config/master.key)\n", "T=$(gh auth token)\nA=$A\n", "# $(cat /etc/x)\nA=$A\n",
                 "S=$(kamal secrets fetch --adapter 1password --account a --from Vault/Item KEY)\nK=$(kamal secrets extract KEY ${S})\n",
                 "K=$(op read op://vault/item/field)\n", "K=$(cat ./.kamal/x | base64 -d)\n", "K=$(/usr/bin/gh auth token)\n",
                 "K=$(gh auth token)\nHEALTH=/up\n"):
        assert read("secret-names", text)["ok"], text
    for text in ("K=$(cat /etc/key)\n", "K=$(cat ~/key)\n", "K=$(cat $HOME/key)\n", "K=$(cat config/../../key)\n",
                 "K=$(cat key.txt)\n", "K=$(cat config/a other)\n", "K=$(gh auth token; cat /x)\n", "K=$(< /x)\n", "K=$(< x)\n",
                 "K=$(bash x.sh)\n", "K=$(~/bin/key)\n", "K=$(../key.sh)\n", "K=$(op read --file=/x)\n", "K='a$(cat \"/x\")'\n",
                 "K=$(echo $(cat /x))\n", "K=\"$(cat \\\n/x)\"\n", "K=\"$(true\ncat /x)\"\n", "K=\"$(cat\n/x)\"\n", "K=$(/home/u/key)\n"):
        answer = read("secret-names", text)
        assert not answer["ok"] and "outside config/" in answer["error"], (text, answer)
    print("ok - secrets may read covered files and ask credential stores, and nothing else on disk")

    yml = "service: x\nservers: [a]\n"
    answer = read("deploy-yml", yml + "a: <%= ENV['ONE'] %>\nb: <%= ENV.fetch(\"TWO\") -%>\nc: <%# note %>\n")
    assert answer["erbNames"] == ["ONE", "TWO"] and not answer["erbOther"], answer
    assert read("deploy-yml", yml)["erbNames"] == [] and not read("deploy-yml", yml)["erbOther"]
    for tag in ("<%= File.read('/x') %>", "<%= ENV['A'] + `cat /x` %>", "<%= ENV.fetch('A') { File.read('/x') } %>", "<% require '/x' %>"):
        assert read("deploy-yml", yml + 'a: "' + tag.replace('"', "'") + '"\n')["erbOther"], tag
    print("ok - ERB may only ask for variables")
