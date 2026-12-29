"""Attack-sequence modelling: kill-chain progression per device + Markov transition rarity."""

import math
from collections import Counter, defaultdict
from typing import Any

# alert category -> kill-chain stage (MITRE ATT&CK tactic order)
STAGES = {
    "discovery": 0, "initial_access": 1, "credential_access": 1, "execution": 2, "privilege_escalation": 3,
    "lateral_movement": 3, "persistence": 4, "defense_evasion": 5, "exfiltration": 6, "impact": 6,
}
STAGE_NAMES = ["Reconnaissance", "Initial access / credentials", "Execution", "Privilege escalation",
               "Persistence", "Defense evasion", "Exfiltration / impact"]
MIN_STAGES = 3


class MarkovModel:
    """First-order Markov chain over event types, learned from the event stream (Laplace smoothed)."""

    def __init__(self, logs: list[dict[str, Any]]):
        self.transitions: dict[str, Counter] = defaultdict(Counter)
        self.vocab: set[str] = set()
        for seq in _per_device(logs).values():
            types = [log.get("event_type", "event") for log in seq]
            self.vocab.update(types)
            for a, b in zip(types, types[1:]):
                self.transitions[a][b] += 1

    def prob(self, a: str, b: str) -> float:
        row = self.transitions.get(a, Counter())
        return (row[b] + 1) / (sum(row.values()) + max(len(self.vocab), 1))

    def rarity(self, types: list[str]) -> float:
        """Mean negative log-likelihood of the chain, normalised to 0..1."""
        if len(types) < 2:
            return 0.0
        nll = [-math.log(self.prob(a, b)) for a, b in zip(types, types[1:])]
        worst = math.log(max(len(self.vocab), 2) + 1)
        return round(min(1.0, (sum(nll) / len(nll)) / worst), 4)


def _per_device(logs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for log in logs:
        if log.get("device_id"):
            out[log["device_id"]].append(log)
    for seq in out.values():
        seq.sort(key=lambda x: x["timestamp"])
    return out


def find_chains(logs: list[dict[str, Any]], categories: dict[str, str]) -> list[dict[str, Any]]:
    """Return per-device kill-chains that advance through >= MIN_STAGES distinct stages in order."""
    model = MarkovModel(logs)
    chains = []
    for device, seq in _per_device(logs).items():
        steps, last_stage = [], -1
        for log in seq:
            stage = STAGES.get(categories.get(log.get("event_type", ""), ""))
            if stage is not None and stage >= last_stage:
                if stage > last_stage:
                    steps.append(log)
                last_stage = stage
        stages = sorted({STAGES[categories[s["event_type"]]] for s in steps})
        if len(stages) >= MIN_STAGES:
            chains.append({"device": device, "logs": steps, "stages": [STAGE_NAMES[s] for s in stages],
                           "rarity": model.rarity([s["event_type"] for s in steps])})
    return chains
