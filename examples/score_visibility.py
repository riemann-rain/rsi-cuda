"""Project archived serial score service onto frozen native decisions, using only local inputs."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
from statistics import median

from examples import competitive_cuda_request as historical
from examples.score_reuse_inputs import live_key
from rsi.physical import schedule_digest
from rsi.schema import events_hash, records_hash, sha256_hex


REGIMES = ("asap", "paced", "soak")
CELLS = ("on_demand", "on_demand-twin", "prefetch_deps")


@dataclass(frozen=True)
class Request:
    request_id: str
    seq_id: str
    task_id: str
    ordinal: int
    decision_ns: int
    phase: str
    menu_size: int
    key: str
    score_signature: str

    @property
    def eligible(self):
        return self.phase == "eval" and self.menu_size >= 2


def indexed(rows, key):
    result = {}
    for row in rows:
        index = key(row)
        if index in result:
            raise ValueError("duplicate source record")
        result[index] = row
    return result


def opportunities(requests):
    """Return per-target earlier sources and a denominator waterfall. Inputs may be unordered."""
    ordered = sorted(requests, key=lambda q: (q.seq_id, q.ordinal))
    if len({q.request_id for q in ordered}) != len(ordered):
        raise ValueError("duplicate request")
    seen = defaultdict(list)
    next_ordinal = Counter()
    clock = {}
    pairs = {}
    same_task = both_eval = both_multi = adjacent = 0
    for q in ordered:
        if q.ordinal != next_ordinal[q.seq_id] or q.decision_ns < clock.get(q.seq_id, 0):
            raise ValueError("incomplete sequence ordinals or nonmonotone native clock")
        next_ordinal[q.seq_id] += 1
        clock[q.seq_id] = q.decision_ns
        group = seen[q.seq_id, q.task_id]
        earlier = [p for p in group if p.decision_ns < q.decision_ns]
        same_task += len(earlier)
        if q.phase == "eval":
            both_eval += sum(p.phase == "eval" for p in earlier)
        if q.eligible:
            eligible = [p for p in earlier if p.eligible]
            both_multi += len(eligible)
            sources = [p for p in eligible if p.key == q.key]
            if any(p.score_signature != q.score_signature for p in sources):
                raise ValueError("identical scoped input has inconsistent archived scores or winner")
            if sources:
                pairs[q] = sources
                adjacent += sum(p.ordinal + 1 == q.ordinal for p in sources)
        group.append(q)
    eligible = [q for q in ordered if q.eligible]
    fan_in = Counter(len(sources) for sources in pairs.values())
    gaps = [q.decision_ns - p.decision_ns for q, sources in pairs.items() for p in sources]
    return pairs, dict(requests=len(ordered), eligible_requests=len(eligible),
                       eligible_sequence_tasks=len({(q.seq_id, q.task_id) for q in eligible}),
                       eligible_scoped_keys=len({q.key for q in eligible}),
                       strictly_earlier_same_task_pairs=same_task, eval_pairs=both_eval,
                       multi_option_eval_pairs=both_multi, exact_pairs=len(gaps),
                       adjacent_exact_pairs=adjacent, nonadjacent_exact_pairs=len(gaps) - adjacent,
                       targets_with_exact_source=len(pairs), targets_without_exact_source=len(eligible) - len(pairs),
                       matching_sequence_tasks=len({(q.seq_id, q.task_id) for q in pairs}),
                       sources_per_matched_target=dict(sorted(fan_in.items())), native_gap_ns=distribution(gaps))


def distribution(values):
    return dict(n=len(values), min=min(values), median=median(values), max=max(values)) if values else None


def measure_opportunities(pairs, durations_by_block):
    """Blocks contain (sequence, {request: service_ns or None}). Missing services stay unknown."""
    target_counts = Counter()
    pair_counts = Counter()
    full_maxima, partial_maxima = [], []
    for sequence, services in durations_by_block:
        for target, sources in pairs.items():
            if target.seq_id != sequence:
                continue
            slacks = []
            for source in sources:
                service = services.get(source.request_id)
                if service is None:
                    pair_counts["unknown"] += 1
                    continue
                if type(service) is not int or service <= 0:
                    raise ValueError("invalid measured source service")
                slack = target.decision_ns - source.decision_ns - service
                slacks.append(slack)
                pair_counts["ready" if slack > 0 else "not_ready"] += 1
            complete = len(slacks) == len(sources)
            if slacks:
                (full_maxima if complete else partial_maxima).append(max(slacks))
            if slacks and max(slacks) > 0:
                target_counts["ready"] += 1
            elif complete:
                target_counts["not_ready"] += 1
            else:
                target_counts["unknown"] += 1
    def counts(counter):
        return dict(total=sum(counter.values()), **{k: counter[k] for k in ("ready", "not_ready", "unknown")})
    return dict(target_repetitions=counts(target_counts), source_target_repetitions=counts(pair_counts),
                complete_target_max_slack_ns=distribution(full_maxima),
                partially_observed_target_max_slack_ns=distribution(partial_maxima))


def jsonl(raw):
    return [json.loads(line) for line in raw.splitlines()]


def native_requests(session, pinned):
    workload, header, host = (json.loads(pinned(name)) for name in ("workload.json", "tokens.json", "host.json"))
    stack = host["stack"]
    if stack["execution"]["candidate_mode"] != "single":
        raise ValueError("historical physical scorer is not serial")
    logic = workload["logic"]
    native = session / "logic" / (logic["run_id"] + "-r0")
    manifest = json.loads((native / "manifest.json").read_bytes())
    logs = {name: jsonl((native / (name + ".jsonl")).read_bytes()) for name in ("events", "decisions", "library")}
    for name, rows in logs.items():
        digest = events_hash(rows) if name == "events" else records_hash(rows)
        if digest != logic["record_hashes"][name]:
            raise ValueError("native records do not match the frozen workload")
    env = manifest["env_fingerprint"]
    environments = {r["record"]["env_fingerprint"] for r in logs["library"] if r["record_type"] == "macro"}
    if environments != {env} or any(manifest[k] != logic[k] for k in ("run_id", "arm", "config_digest")):
        raise ValueError("native run or environment mismatch")
    decisions = indexed(logs["decisions"], lambda r: r["decision_id"])
    arrivals = indexed((r for r in logs["events"] if r["type"] == "task_arrived"),
                       lambda r: (r["seq_id"], r["task_id"]))
    texts = indexed(jsonl(pinned("workload.text.jsonl")), lambda r: r["request_id"])
    tokens = indexed(jsonl(pinned("workload.tokens.jsonl")), lambda r: r["request_id"])
    raw_choices = pinned("on_demand/choices.jsonl")
    choices = indexed(historical.read_choices(raw_choices), lambda r: r["request_id"])
    for cell in ("on_demand-twin", "prefetch_deps", "recompute"):
        historical.checked(pinned(cell + "/choices.jsonl"), historical.CHOICES)
    source_decisions = {t["source_decision_id"] for t in texts.values()}
    if texts.keys() != tokens.keys() or texts.keys() != choices.keys() or len(source_decisions) != len(texts):
        raise ValueError("token, decision or choice inventory mismatch")
    requests = []
    for rid, t in texts.items():
        d, tok, c = decisions[t["source_decision_id"]], tokens[rid], choices[rid]
        a = arrivals[t["seq_id"], t["task_id"]]["payload"]
        if (any(c[k] != t[k] for k in ("seq_id", "task_id", "ordinal", "attempt_no", "step_index")) or
                any(d[k] != t[k] for k in ("seq_id", "task_id", "step_index", "state_kind")) or
                a["theorem_fingerprint"] != t["theorem_fingerprint"] or a["deadline_ns"] != d["deadline_ns"] or
                t["logical_ns"] != d["decision_ns"] or d["menu"] != c["option_ids"] or
                c["n_tokens"] != list(map(len, tok["candidate_ids"]))):
            raise ValueError("native decision, ordered scores and request disagree")
        library = t["library_key"]
        ids = dict(env=header["prepend_token_ids"] + header["preamble_ids"], lib=header["library_ids"][library],
                   task=tok["task_ids"], candidates=tok["candidate_ids"])
        request, deps = historical.decision_input(rid, ids, header["dependency_keys"]["env"],
                                                  header["dependency_keys"]["lib"][library])
        bounds = [dict(option_id=v["option_id"], kind=v["kind"], steps_sha256=sha256_hex(v["steps"]),
                       check_input_hash=v["check_input_hash"]) for v in t["candidates"]]
        scope = dict(seq_id=d["seq_id"], phase=a["phase"], task_id=d["task_id"],
                     theorem_fingerprint=a["theorem_fingerprint"], env_fingerprint=env,
                     library_version=d["library_version"], scoring_rule=workload["scoring_rule"],
                     menu=d["menu"], bound_candidates=bounds)
        key = live_key(request, deps, scope, host["model"], stack, host["inventory"]["devices"], "serial")
        signature = sha256_hex({k: c[k] for k in ("logprob_bits_sha256", "score_sum", "ranking", "choice_id")})
        requests.append(Request(rid, d["seq_id"], d["task_id"], t["ordinal"], d["decision_ns"],
                                a["phase"], len(d["menu"]), key, signature))
    return requests


def physical_intervals(blocks, chunks, requests):
    """Join actual blocks including soak's restarted numbering, never across physical replicas."""
    def block_key(row):
        return row["regime"], row["block_no"]
    actual = indexed(blocks, block_key)
    expected = defaultdict(set)
    for q in requests:
        expected[q.seq_id].add(q.request_id)
    durations = defaultdict(dict)
    for c in chunks:
        if c["kind"] != "decision":
            continue
        key = block_key(c)
        b = actual.get(key)
        if b is None or any(c[k] != b[k] for k in ("seq_id", "cell", "clock", "layout")):
            raise ValueError("decision chunk does not belong to the measured block")
        rid = c["request_id"]
        if rid not in expected[b["seq_id"]] or rid in durations[key]:
            raise ValueError("unknown or duplicate physical request in block")
        service = None
        if b["complete"] and b["status"] == c["status"] == "measured":
            service = c["service_ns"]
            if (b["clock"] != "perf_counter_ns" or not b["start_ns"] <= c["start_ns"] < c["end_ns"] <= b["end_ns"]
                    or c["end_ns"] - c["start_ns"] != service or not 0 <= c["select_ns"] <= service):
                raise ValueError("invalid archived physical interval")
        durations[key][rid] = service
    cells = defaultdict(list)
    for key, b in actual.items():
        values = durations[key]
        if b["seq_id"] not in expected:
            raise ValueError("physical block references an unknown native sequence")
        if (b["complete"] and b["status"] == "measured" and
                (values.keys() != expected[b["seq_id"]] or b["n_requests"] != len(values))):
            raise ValueError("complete physical block lacks the full request ledger")
        if b["cell"] in CELLS and b["regime"] in REGIMES:
            cells[b["regime"], b["cell"]].append((b["seq_id"], values))
    return cells


def check_schedule(blocks, schedule, frozen, sequences):
    """Keep every planned repetition; the separately numbered soak uses one pass per cell and sequence per round."""
    if schedule_digest(schedule) != schedule["schedule_digest"] or schedule["schedule_digest"] != frozen["schedule_digest"]:
        raise ValueError("physical schedule digest mismatch")
    def key(row):
        return row["regime"], row["block_no"]
    planned = indexed(schedule["blocks"], key)
    actual = indexed((r for r in blocks if r["regime"] != "soak"), key)
    if planned.keys() != actual.keys() or any(any(actual[k][f] != v for f, v in p.items()) for k, p in planned.items()):
        raise ValueError("physical block missing from or inconsistent with the frozen schedule")
    expected_soak = Counter((i, seq, cell) for i in range(frozen["soak"]["rounds"]) for seq in sequences
                            for cell in schedule["regimes"]["asap"]["cells"])
    actual_soak = Counter((r["cycle"], r["seq_id"], r["cell"]) for r in blocks if r["regime"] == "soak")
    if actual_soak != expected_soak:
        raise ValueError("soak coverage disagrees with the archived rounds, sequences or cells")


def audit(session):
    session = Path(session)
    def read(name, digest):
        return historical.checked((session / name).read_bytes(), digest)
    frozen = json.loads(read("session.json", historical.FILES["session.json"]))
    if frozen["session_id"] != historical.SESSION or frozen["status"] != "complete":
        raise ValueError("unexpected archive")
    def pinned(name):
        digest = frozen["files"].get(name, historical.FILES.get(name))
        if not digest or (name in historical.FILES and digest != historical.FILES[name]):
            raise ValueError("unrecognized input digest")
        return read(name, digest)
    requests = native_requests(session, pinned)
    pairs, census = opportunities(requests)
    blocks = jsonl(pinned("blocks.jsonl"))
    check_schedule(blocks, json.loads(pinned("schedule.json")), frozen, {q.seq_id for q in requests})
    cells = physical_intervals(blocks, jsonl(pinned("chunks.jsonl")), requests)
    measurements = {}
    for regime in REGIMES:
        measurements[regime] = {}
        for cell in CELLS:
            blocks = cells[regime, cell]
            if not blocks:
                raise ValueError("missing physical regime or cell")
            measurements[regime][cell] = dict(blocks=len(blocks), **measure_opportunities(pairs, blocks))
    return dict(scope="earlier multi-option eval decisions in the same frozen native sequence and task",
                timing="native decision gap minus archived serial source service including host selection",
                visibility="positive slack only; zero queue and publication overhead; one opportunity per target and block",
                regimes="ASAP primary; paced separate; soak warm-up is descriptive only",
                evidence="historical service replay; native cache use, rerouting and proof outcomes were not measured",
                requests=census, measurements=measurements)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    print(json.dumps(audit(parser.parse_args().session), indent=2))
