# Running the benchmark

Runs the 22 office tasks behind [BENCHMARK.md](../BENCHMARK.md) (11 Calc, 11 Writer) on any OpenRouter
model that supports tools, and checks each result in the document.

## Before the first run (Ubuntu)

- LibreOffice 24.8 or newer with `python3-uno`, plus `xvfb` for the hidden display
  (`sudo apt install xvfb`).
- An OpenRouter key: `OPENROUTER_API_KEY` in `gateway/.env`, or set in the environment.

## Run it

```bash
python3 benchmark/run.py deepseek/deepseek-v4.1-flash-1214 --runs 2
```

| Option | Meaning |
| --- | --- |
| `--runs N` | Repeat all tasks N times. Use 2 or more: a one-task difference is noise. |
| `--effort low` | Reasoning effort. The gateway sends `low` for DeepSeek; without this option nothing is sent. |
| `--half calc` | Only the Calc (or `writer`) tasks. |
| `--only "Filtered count"` | Only this task; needs `--half`. Good for a quick check. |

One run takes about 10 to 20 minutes and has cost $0.02 to $0.50, depending on the model. Calc and Writer
run side by side. The gateway does not need to be running, and your own LibreOffice, its settings and the
files in `samples/` are not touched.

Results go to `benchmark/results/<model>-<time>/` (not committed): `summary.md` with the scores, a `.json`
with every reply, tool call and check, and a `.log` per half. If a run fails, `benchmark/work/` keeps its
LibreOffice profile and logs; delete it when done.

## Files

| File | Purpose |
| --- | --- |
| `run.py` | Builds the extension, starts everything, writes the summary. |
| `harness.py` | Plays the sidebar: prompt, document context, model calls, tool calls. |
| `scenarios.py`, `writer_scenarios.py` | The tasks and their checks. |
| `make_csv.py` | Writes the sales register and its correct figures. |
| `proxy.py` | Passes the extension's own model calls to OpenRouter. |
