"""
CortexKG vs plain long-context prompting: token consumption benchmark.

For every scenario x context size it measures
  baseline : full context stuffed into the prompt, every question
  cortexkg : one-time graph extraction (ingestion) + graph-augmented prompt per question
and reports per-prompt tokens, ingestion cost, break-even point and answer accuracy.

Run:  python benchmark.py --sizes 0 2000 8000 16000
"""
import argparse
import csv
import json
import math
import os
import statistics as st
import sys
import time
from pathlib import Path

# --- Path configuration (sibling 'app' directory) ---
current_dir = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.abspath(os.path.join(current_dir, ".."))
app_dir = os.path.join(parent_dir, "app")
for p in (app_dir, parent_dir, current_dir):
    if p not in sys.path:
        sys.path.insert(0, p)

# --- App imports ---
from config_manager import load_config
from llm_service import extract_knowledge, get_llm, build_system_instruction
from graph_service import initialize_graph, update_graph
from langchain_core.messages import SystemMessage, HumanMessage

# --- Local imports ---
from scenarios import BENCHMARK_SUITE
from benchmarks.long_context import build_long_context
from benchmarks.token_meter import HAS_USAGE_CALLBACK, count_tokens, track_usage

if not HAS_USAGE_CALLBACK:
    sys.exit("Provider-reported token usage needs a newer langchain-core:\n"
             "  pip install -U langchain-core")

CUMULATIVE_Q = (1, 10, 100)


# ----------------------------------------------------------------------------- runners
def run_baseline(llm, level, question, context_text):
    system = build_system_instruction(response_level=level, use_knowledge=False, graph=initialize_graph())
    user = f"Context:\n{context_text}\n\nQuestion: {question}"
    with track_usage() as usage:
        t0 = time.time()
        resp = llm.invoke([SystemMessage(content=system), HumanMessage(content=user)])
        latency = time.time() - t0
    return dict(
        answer=resp.content.strip(), usage=usage, latency=latency,
        counted_prompt=count_tokens(system) + count_tokens(user),
        graph_context_tokens=0, nodes=0, edges=0,
        ingest_prompt=0, ingest_completion=0, ingest_time=0.0,
    )


def run_cortexkg(llm, conn, level, question, docs):
    graph = initialize_graph()
    with track_usage() as ingest:
        t0 = time.time()
        for text in docs:  # every document goes through extraction once
            kg = extract_knowledge(text=text, **conn)
            graph = update_graph(graph, kg)
        ingest_time = time.time() - t0

    empty_system = build_system_instruction(response_level=level, use_knowledge=False, graph=initialize_graph())
    system = build_system_instruction(response_level=level, use_knowledge=True, graph=graph)
    with track_usage() as usage:
        t0 = time.time()
        resp = llm.invoke([SystemMessage(content=system), HumanMessage(content=question)])
        latency = time.time() - t0
    return dict(
        answer=resp.content.strip(), usage=usage, latency=latency,
        counted_prompt=count_tokens(system) + count_tokens(question),
        graph_context_tokens=max(0, count_tokens(system) - count_tokens(empty_system)),
        nodes=len(graph.nodes), edges=len(graph.edges),
        ingest_prompt=ingest.prompt, ingest_completion=ingest.completion, ingest_time=ingest_time,
    )


def evaluate_answer(response: str, key_entities: list[str]) -> bool:
    r = response.lower()
    return all(e.lower() in r for e in key_entities)


# ----------------------------------------------------------------------------- analysis
def summarize(rows):
    pairs = {}
    for r in rows:
        pairs.setdefault((r["scenario"], r["target_tokens"]), {})[r["approach"]] = r
    by_size = {}
    for (_, size), p in pairs.items():
        if len(p) == 2:
            by_size.setdefault(size, []).append(p)

    out = []
    for size, ps in sorted(by_size.items()):
        mean = lambda f: st.mean(f(p) for p in ps)
        b_prompt = mean(lambda p: p["baseline"]["prompt_tokens"])
        k_prompt = mean(lambda p: p["cortexkg"]["prompt_tokens"])
        b_tot = mean(lambda p: p["baseline"]["prompt_tokens"] + p["baseline"]["completion_tokens"])
        k_tot = mean(lambda p: p["cortexkg"]["prompt_tokens"] + p["cortexkg"]["completion_tokens"])
        ingest = mean(lambda p: p["cortexkg"]["ingest_prompt"] + p["cortexkg"]["ingest_completion"])
        gap = b_tot - k_tot
        e = {
            "context_tokens": round(mean(lambda p: p["baseline"]["prompt_tokens_counted"])),
            "baseline_prompt": round(b_prompt),
            "cortexkg_prompt": round(k_prompt),
            "graph_ctx_tokens": round(mean(lambda p: p["cortexkg"]["graph_context_tokens"])),
            "prompt_reduction_pct": round(100 * (1 - k_prompt / b_prompt), 1),
            "ingest_tokens": round(ingest),
            "break_even_queries": math.ceil(ingest / gap) if gap > 0 else None,
            "graph_nodes": round(mean(lambda p: p["cortexkg"]["nodes"])),
            "graph_edges": round(mean(lambda p: p["cortexkg"]["edges"])),
            "baseline_acc": round(mean(lambda p: p["baseline"]["correct"]), 2),
            "cortexkg_acc": round(mean(lambda p: p["cortexkg"]["correct"]), 2),
            "baseline_latency_s": round(mean(lambda p: p["baseline"]["latency"]), 2),
            "cortexkg_latency_s": round(mean(lambda p: p["cortexkg"]["latency"]), 2),
            "truncation_suspected": any(p["baseline"]["truncated"] for p in ps),
        }
        for q in CUMULATIVE_Q:
            base, kg = b_tot * q, ingest + k_tot * q
            e[f"cumulative_saving_pct_{q}q"] = round(100 * (1 - kg / base), 1)
        e["_b_tot"], e["_k_tot"], e["_ingest"] = b_tot, k_tot, ingest  # for plotting
        out.append(e)
    return out


def print_report(summary):
    cols = [c for c in summary[0] if not c.startswith("_")]
    for s in summary:
        print(f"\n=== context ≈ {s['context_tokens']} tokens ===")
        for c in cols:
            print(f"  {c:<28}: {s[c]}")
    if any(s["truncation_suspected"] for s in summary):
        print("\n⚠️  Baseline prompt tokens reported by the provider are far below the counted size: the server "
              "is probably truncating the context (Ollama defaults to a small num_ctx).\n"
              "   Raise it (e.g. OLLAMA_CONTEXT_LENGTH=32768) and rerun, otherwise the baseline looks cheaper "
              "and less accurate than it really is.")


def write_markdown(summary, path, meta):
    lines = [f"# CortexKG token benchmark\n", f"Provider: **{meta['provider']}** · Model: **{meta['model']}**\n",
             "## Per-question prompt tokens\n",
             "| Context | Baseline prompt | CortexKG prompt | Graph ctx | Reduction | Baseline acc | CortexKG acc |",
             "|---|---|---|---|---|---|---|"]
    for s in summary:
        lines.append(f"| {s['context_tokens']} | {s['baseline_prompt']} | {s['cortexkg_prompt']} | "
                     f"{s['graph_ctx_tokens']} | {s['prompt_reduction_pct']}% | {s['baseline_acc']} | {s['cortexkg_acc']} |")
    lines += ["\n## Including one-time graph extraction (total tokens = prompt + completion)\n",
              "| Context | Ingestion tokens | Break-even (questions) | Saving @1q | @10q | @100q |",
              "|---|---|---|---|---|---|"]
    for s in summary:
        lines.append(f"| {s['context_tokens']} | {s['ingest_tokens']} | {s['break_even_queries'] or 'never'} | "
                     f"{s['cumulative_saving_pct_1q']}% | {s['cumulative_saving_pct_10q']}% | "
                     f"{s['cumulative_saving_pct_100q']}% |")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def plot(summary, path):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return
    xs = [s["context_tokens"] for s in summary]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4))
    a1.plot(xs, [s["baseline_prompt"] for s in summary], "o-", label="Plain context")
    a1.plot(xs, [s["cortexkg_prompt"] for s in summary], "o-", label="CortexKG")
    a1.set(xlabel="Context size (tokens)", ylabel="Prompt tokens per question", title="Per-question prompt")
    a1.legend()
    big = summary[-1]
    qs = range(0, 101)
    a2.plot(qs, [big["_b_tot"] * q for q in qs], label="Plain context")
    a2.plot(qs, [big["_ingest"] + big["_k_tot"] * q for q in qs], label="CortexKG (incl. extraction)")
    a2.set(xlabel="Questions asked on the same context", ylabel="Cumulative tokens",
           title=f"Cumulative cost @ ~{big['context_tokens']} tokens")
    a2.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=150)


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", type=int, nargs="+", default=[0, 2000, 8000, 16000],
                    help="target context sizes in tokens (0 = scenario documents only)")
    ap.add_argument("--scenarios", nargs="*", help="only these scenario ids")
    ap.add_argument("--level", default="Medium", help="response level for build_system_instruction")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--filler-sentences", type=int, default=3, help="sentences per filler document")
    ap.add_argument("--out", default=str(Path(current_dir) / "results"))
    args = ap.parse_args()

    cfg = load_config()
    provider = cfg["provider"]
    p_cfg = cfg["providers"][provider]
    conn = dict(provider=provider, model_name=p_cfg.get("model_name", ""),
                api_key=p_cfg.get("api_key", ""), base_url=p_cfg.get("base_url", ""))
    llm = get_llm(conn["provider"], conn["model_name"], conn["api_key"], conn["base_url"], temperature=0.0)

    suite = [t for t in BENCHMARK_SUITE if not args.scenarios or t["id"] in args.scenarios]
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"🚀 CortexKG token benchmark | {provider} | {conn['model_name']} | sizes={args.sizes}")
    rows = []
    for test in suite:
        for size in args.sizes:
            docs, needles = build_long_context(test["documents"], size, test["key_entities"],
                                               seed=args.seed, filler_sentences=args.filler_sentences)
            context_text = "\n".join(docs)
            print(f"\n--- {test['id']} | target {size} | {len(docs)} docs | ~{count_tokens(context_text)} tokens "
                  f"| needles at {[round(100 * i / len(docs)) for i in needles]}% ---")
            try:
                runs = {
                    "baseline": run_baseline(llm, args.level, test["question"], context_text),
                    "cortexkg": run_cortexkg(llm, conn, args.level, test["question"], docs),
                }
            except Exception as exc:  # keep long runs alive
                print(f"   ❌ failed: {exc}")
                continue

            for approach, r in runs.items():
                reported = r["usage"].prompt
                prompt = reported or r["counted_prompt"]
                row = dict(
                    scenario=test["id"], target_tokens=size, approach=approach, docs=len(docs),
                    prompt_tokens=prompt, prompt_tokens_reported=reported,
                    prompt_tokens_counted=r["counted_prompt"], completion_tokens=r["usage"].completion,
                    graph_context_tokens=r["graph_context_tokens"], nodes=r["nodes"], edges=r["edges"],
                    ingest_prompt=r["ingest_prompt"], ingest_completion=r["ingest_completion"],
                    ingest_time=round(r["ingest_time"], 2), latency=round(r["latency"], 2),
                    correct=int(evaluate_answer(r["answer"], test["key_entities"])),
                    truncated=bool(approach == "baseline" and reported and reported < 0.7 * r["counted_prompt"]),
                    answer=r["answer"][:300],
                )
                rows.append(row)
                print(f"   {approach:<9} prompt={prompt:<6} completion={row['completion_tokens']:<5} "
                      f"{'✅' if row['correct'] else '❌'} {row['latency']}s"
                      + (f" | graph {r['nodes']}n/{r['edges']}e, ingest "
                         f"{r['ingest_prompt'] + r['ingest_completion']} tok" if approach == "cortexkg" else ""))

            # persist after every case so a crash never loses a long run
            with open(out_dir / "per_prompt.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=rows[0].keys())
                w.writeheader()
                w.writerows(rows)

    if not rows:
        sys.exit("No successful runs.")
    summary = summarize(rows)
    print_report(summary)
    (out_dir / "summary.json").write_text(
        json.dumps([{k: v for k, v in s.items() if not k.startswith("_")} for s in summary], indent=2))
    write_markdown(summary, out_dir / "report.md", {"provider": provider, "model": conn["model_name"]})
    plot(summary, out_dir / "token_curves.png")
    print(f"\nSaved: {out_dir}/per_prompt.csv · summary.json · report.md · token_curves.png")


if __name__ == "__main__":
    main()