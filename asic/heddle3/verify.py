"""Compare the reference forward pass with a running Ollama server on the same model file.

Ollama generates greedily and reports the log-probability of each token it
chose and of the most likely alternatives. The reference is fed the same
tokens and must rank and score them the same way. The model file is the one
Ollama itself loads, found through its API. Standard library plus the
modules beside this file.
"""
import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reader  # noqa: E402
from machine import Machine  # noqa: E402
from model import Reference, log_softmax  # noqa: E402
from tokenizer import Tokenizer  # noqa: E402

PROMPTS = [
    "The capital of France is",
    "def fibonacci(n):\n    \"\"\"Return the n-th Fibonacci number.\"\"\"\n",
    "<|im_start|>user\nName three primary colors.<|im_end|>\n<|im_start|>assistant\n",
    "A printed circuit board is",
    "In 1969, the first humans to walk on the Moon were",
    "SELECT name, email FROM users WHERE",
]


def call(host, path, payload):
    request = urllib.request.Request(f"{host}{path}", json.dumps(payload).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as reply:
        return json.loads(reply.read())


def raw_bytes(entry):
    """Bytes of a reported token. Ollama leaves the field out for some tokens and gives only text."""
    return bytes(entry["bytes"]) if entry.get("bytes") is not None else entry["token"].encode("utf-8")


def model_file(host, name):
    """Path of the GGUF file Ollama loads for a model name."""
    text = call(host, "/api/show", {"model": name})["modelfile"]
    found = re.search(r"^FROM (.+)$", text, re.MULTILINE)
    if not found or not Path(found.group(1).strip()).is_file():
        raise SystemExit(f"cannot locate the model file of {name}")
    return Path(found.group(1).strip())


def generate(host, name, prompt, count, top, cpu=False):
    """Greedy generation with every sampling adjustment turned off."""
    options = {"temperature": 0, "seed": 1, "num_predict": count, "num_ctx": 2048, "top_k": 0, "top_p": 1.0,
               "min_p": 0.0, "repeat_penalty": 1.0, "presence_penalty": 0.0, "frequency_penalty": 0.0}
    # Always name the device. Left unset, Ollama keeps whichever copy of the model is already loaded.
    options["num_gpu"] = 0 if cpu else 999
    reply = call(host, "/api/generate", {"model": name, "prompt": prompt, "raw": True, "stream": False,
                                         "logprobs": True, "top_logprobs": top, "options": options})
    return reply


def noise_floor(host, name, count, top):
    """How far Ollama's processor and graphics-card runs of one file differ from each other."""
    worst = total = 0.0
    positions = same = 0
    for prompt in PROMPTS:
        on_gpu = generate(host, name, prompt, count, top)["logprobs"]
        on_cpu = generate(host, name, prompt, count, top, cpu=True)["logprobs"]
        for a, b in zip(on_gpu, on_cpu):
            positions += 1
            if raw_bytes(a) != raw_bytes(b):
                break  # the two texts part ways here; later positions are not comparable
            same += 1
            gap = abs(a["logprob"] - b["logprob"])
            worst, total = max(worst, gap), total + gap
    return {"model": name, "positions": positions, "same_choice": same, "mean": total / max(same, 1),
            "worst": worst}


def build(file, bits, block, integer, gpu):
    """The implementation under test."""
    if gpu:
        import gpu as on_card
        return on_card.GpuMachine(file) if integer else on_card.GpuReference(file, bits, activation_block=block)
    return Machine(file) if integer else Reference(file, bits, activation_block=block)


def compare(host, name, count, top, bits, cpu=False, block=None, integer=False, gpu=False, prompts=None):
    path = model_file(host, name)
    # Collect Ollama's answers first and unload it, so both never need the graphics card at once.
    replies = [generate(host, name, prompt, count, top, cpu) for prompt in (prompts or PROMPTS)]
    call(host, "/api/generate", {"model": name, "keep_alive": 0})
    file = reader.File(path)
    tokenizer = Tokenizer(file.metadata)
    by_bytes = {}
    for number in range(len(tokenizer.tokens)):
        by_bytes.setdefault(tokenizer.token_bytes(number), number)
    model = build(file, bits, block, integer, gpu)
    totals = {"positions": 0, "same_choice": 0, "prompt_count_ok": 0, "prompts": 0, "worst": 0.0,
              "sum": 0.0, "alternatives": 0, "worst_alternative": 0.0, "seconds": 0.0, "tokens_run": 0,
              "worst_margin_when_different": 0.0}
    for prompt, reply in zip(prompts or PROMPTS, replies):
        ids = tokenizer.encode(prompt)
        totals["prompts"] += 1
        totals["prompt_count_ok"] += int(reply.get("prompt_eval_count") in (len(ids), None))
        model.reset()
        start = time.time()
        for token in ids:
            logits = model.step(token)
        for entry in reply["logprobs"]:
            ours = log_softmax(logits)
            theirs = by_bytes.get(raw_bytes(entry))
            if theirs is None:
                raise SystemExit(f"Ollama produced a token this vocabulary cannot name: {entry['token']!r}")
            best = int(np.argmax(ours))
            totals["positions"] += 1
            totals["same_choice"] += int(best == theirs)
            if best != theirs:  # how close the two candidates were, in the reference's own scores
                totals["worst_margin_when_different"] = max(totals["worst_margin_when_different"],
                                                            float(ours[best] - ours[theirs]))
            gap = abs(float(ours[theirs]) - entry["logprob"])
            totals["worst"], totals["sum"] = max(totals["worst"], gap), totals["sum"] + gap
            for other in entry.get("top_logprobs", []):
                number = by_bytes.get(raw_bytes(other))
                if number is not None:
                    totals["alternatives"] += 1
                    totals["worst_alternative"] = max(totals["worst_alternative"],
                                                      abs(float(ours[number]) - other["logprob"]))
            logits = model.step(theirs)  # continue on Ollama's own text
        totals["seconds"] += time.time() - start
        totals["tokens_run"] += len(ids) + len(reply["logprobs"])
    totals["mean"] = totals.pop("sum") / max(totals["positions"], 1)
    totals["file"], totals["model"], totals["activation_bits"] = path.name[:19], name, bits
    totals["activation_block"] = block
    totals["implementation"] = ("integer machine" if integer else "float reference") + (" on the card" if gpu else "")
    totals["ollama_on"] = "cpu" if cpu else "gpu"
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", help="Ollama model name, for example hf.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF:Q4_K_M")
    parser.add_argument("--host", default="http://localhost:11434")
    parser.add_argument("--tokens", type=int, default=24, help="tokens generated per prompt")
    parser.add_argument("--top", type=int, default=10, help="alternatives compared at each position")
    parser.add_argument("--activation-bits", type=int, help="model an integer datapath of this width")
    parser.add_argument("--activation-block", type=int, help="values sharing one scale (default: the whole vector)")
    parser.add_argument("--machine", action="store_true", help="run the integer machine instead of the reference")
    parser.add_argument("--gpu", action="store_true", help="run our matrix products on the graphics card")
    parser.add_argument("--cpu", action="store_true", help="have Ollama compute on the processor only")
    parser.add_argument("--noise-floor", action="store_true",
                        help="compare Ollama's processor and graphics-card runs with each other instead")
    parser.add_argument("--json", type=Path, help="also write the result here")
    args = parser.parse_args()
    if args.noise_floor:
        print(json.dumps(noise_floor(args.host, args.model, args.tokens, args.top), indent=1))
        return
    result = compare(args.host, args.model, args.tokens, args.top, args.activation_bits, args.cpu,
                     args.activation_block, args.machine, args.gpu)
    print(json.dumps(result, indent=1))
    if args.json:
        args.json.write_text(json.dumps(result, indent=1) + "\n")
    if result["prompt_count_ok"] != result["prompts"]:
        raise SystemExit("prompt token counts differ from Ollama's")


if __name__ == "__main__":
    main()
