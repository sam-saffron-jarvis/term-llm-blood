#!/usr/bin/env python3
"""Swarm preflight and profile/model precedence checks over loopback only.

Run with: python3 -B tests/swarm/test_swarm_preflight.py ./term-llm [unittest options].

The first row of each rejected roster is a valid profile and would reach the
synthetic proxy if admitted. A later row either misses exact profile lookup or
selects an unsupported provider, so the invocation must fail before discovery,
POST, or any partial receipt. The positive cases use the pinned authorized
selector and unique profile system instructions to check scoping and
CLI/manifest precedence without live providers.
"""

from pathlib import Path
import json
import sys
import unittest

from swarm_fixture import MODEL, SELECTOR, SwarmFixture
from test_swarm_board import tool


REPLY = "PREFLIGHT-SYNTHETIC-REPLY"
MANIFEST_MODEL = "gpt-6.2-sol-high"
BINARY = sys.argv[1] if len(sys.argv) > 1 else None


def write_profile(fx, name, *, system=None, provider=None, model=None):
    """Create one exact user profile and return its directory."""
    config_home = fx.env.get("XDG_CONFIG_HOME")
    base = Path(config_home) if config_home else Path(fx.env["HOME"]) / ".config"
    folder = base / "term-llm" / "agents" / name
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"name: {name}"]
    if provider is not None:
        lines.append(f"provider: {provider}")
    if model is not None:
        lines.append(f"model: {model}")
    (folder / "agent.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if system is not None:
        (folder / "system.md").write_text(system, encoding="utf-8")
    return folder


def write_roster(fx, filename, agents):
    """Write a strict static-subset roster under the fixture cwd."""
    path = fx.cwd / filename
    source = "export default " + json.dumps(
        {"agents": agents, "tools": []}, ensure_ascii=False
    ) + ";\n"
    path.write_text(source, encoding="utf-8")
    return path


def wire_text(body):
    return json.dumps(body, ensure_ascii=False, sort_keys=True)


class SwarmPreflight(unittest.TestCase):
    def assert_rejected_before_traffic(self, fx, result, label):
        self.assertEqual(result.returncode, 1, (label, result.stderr))
        self.assertEqual(result.stdout, b"", f"{label}: emitted partial receipts")
        self.assertTrue(result.stderr.strip(), f"{label}: missing diagnostic")
        self.assertLessEqual(len(result.stderr), 4096, f"{label}: oversized diagnostic")
        self.assertEqual(fx.gets, 0, f"{label}: discovery contacted")
        self.assertEqual(fx.posts, 0, f"{label}: provider POST sent")
        self.assertEqual(fx.requests, [], f"{label}: provider request recorded")
        self.assertEqual(fx.traffic, [], f"{label}: attempted proxy traffic")
        self.assertEqual(fx.active, 0, f"{label}: provider handler active")

    def assert_wire_model(self, body, full_model):
        base, effort = full_model.rsplit("-", 1)
        self.assertEqual(body.get("model"), base, body)
        reasoning = body.get("reasoning")
        self.assertIsInstance(reasoning, dict, body)
        self.assertEqual(reasoning.get("effort"), effort, body)

    def assert_receipts(self, fx, result, expected):
        """Check unique JSONL receipts mapped by roster ID."""
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, b"")
        self.assertTrue(result.stdout.endswith(b"\n"), result.stdout)
        lines = result.stdout.splitlines()
        self.assertTrue(all(lines), lines)
        receipts = [json.loads(line) for line in lines]
        self.assertEqual(len(receipts), len(expected), receipts)
        by_id = {}
        for receipt in receipts:
            self.assertNotIn(receipt["id"], by_id, receipts)
            by_id[receipt["id"]] = receipt
        self.assertEqual(set(by_id), set(expected), receipts)
        for member_id, (agent, model) in expected.items():
            receipt = by_id[member_id]
            self.assertEqual(receipt["agent"], agent, receipt)
            self.assertEqual(receipt["provider"], "chatgpt", receipt)
            self.assertEqual(receipt["model"], model, receipt)
            self.assertEqual(receipt["output"], REPLY, receipt)
            self.assertFalse(receipt.get("error"), receipt)
        return by_id

    def test_later_missing_profile_fails_before_discovery_or_receipts(self):
        with SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
            valid = "n06-preflight-valid"
            write_profile(fx, valid, provider="chatgpt", model=MODEL,
                          system="N06-VALID-PROFILE-INSTRUCTIONS\n")
            roster = write_roster(fx, "missing-profile.js", [
                {"agent": valid, "prompt": "first valid roster row"},
                {"agent": "n06-preflight-absent", "prompt": "later missing profile row"},
            ])
            result = fx.run("swarm", "--json", "--concurrency", "1", roster.name)
            self.assert_rejected_before_traffic(fx, result, "missing profile")

    def test_later_unsupported_provider_fails_before_discovery_or_receipts(self):
        with SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
            valid = "n06-preflight-valid"
            local = "n06-preflight-local"
            write_profile(fx, valid, provider="chatgpt", model=MODEL,
                          system="N06-VALID-PROFILE-INSTRUCTIONS\n")
            write_profile(fx, local, provider="ollama", model="fixture-local",
                          system="N06-LOCAL-PROFILE-INSTRUCTIONS\n")

            manifest_roster = write_roster(fx, "unsupported-manifest.js", [
                {"agent": valid, "prompt": "first valid roster row"},
                {
                    "agent": valid,
                    "prompt": "later manifest unsupported provider row",
                    "model": "ollama:fixture-local",
                },
            ])
            result = fx.run("swarm", "--json", "--concurrency", "1", manifest_roster.name)
            self.assert_rejected_before_traffic(fx, result, "manifest unsupported provider")

            profile_roster = write_roster(fx, "unsupported-profile.js", [
                {"agent": valid, "prompt": "first valid roster row"},
                {"agent": local, "prompt": "later profile unsupported provider row"},
            ])
            result = fx.run("swarm", "--json", "--concurrency", "1", profile_roster.name)
            self.assert_rejected_before_traffic(fx, result, "profile unsupported provider")

    def test_profile_instructions_reach_only_selected_workers(self):
        alpha = "n06-instructions-alpha"
        beta = "n06-instructions-beta"
        unused = "n06-instructions-unused"
        alpha_note = "N06-ALPHA-INSTRUCTIONS-7C21"
        beta_note = "N06-BETA-INSTRUCTIONS-5D03"
        unused_note = "N06-UNUSED-INSTRUCTIONS-91BE"
        alpha_prompt = "alpha-only prompt B43E"
        beta_prompt = "beta-only prompt E812"

        with SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
            write_profile(fx, alpha, system=f"{alpha_note}\nAlpha worker policy.\n")
            write_profile(fx, beta, system=f"{beta_note}\nBeta worker policy.\n")
            write_profile(fx, unused, system=f"{unused_note}\nNever selected.\n")
            roster = write_roster(fx, "instructions.js", [
                {"agent": alpha, "prompt": alpha_prompt},
                {"agent": beta, "prompt": beta_prompt},
            ])
            result = fx.run("swarm", "--json", "--concurrency", "1", roster.name)
            self.assert_receipts(fx, result, {
                "w01": (alpha, MODEL),
                "w02": (beta, MODEL),
            })
            self.assertEqual(fx.gets, 1, "discovery must be shared")
            self.assertEqual(fx.posts, 2, "one request per selected profile")
            self.assertEqual(fx.active, 0)
            self.assertEqual(len(fx.requests), 2)

            texts = [wire_text(body) for body in fx.requests]
            for body in fx.requests:
                self.assert_wire_model(body, MODEL)
            locations = {}
            for note in (alpha_note, beta_note):
                found = [i for i, text in enumerate(texts) if note in text]
                self.assertEqual(len(found), 1, (note, texts))
                locations[note] = found[0]
            self.assertNotEqual(locations[alpha_note], locations[beta_note])
            for text in texts:
                self.assertNotIn(unused_note, text)

            alpha_text = texts[locations[alpha_note]]
            beta_text = texts[locations[beta_note]]
            self.assertIn(alpha_prompt, alpha_text)
            self.assertNotIn(beta_prompt, alpha_text)
            self.assertNotIn(beta_note, alpha_text)
            self.assertIn(beta_prompt, beta_text)
            self.assertNotIn(alpha_prompt, beta_text)
            self.assertNotIn(alpha_note, beta_text)

            for line in result.stdout.splitlines():
                receipt = json.loads(line)
                for note in (alpha_note, beta_note, unused_note):
                    self.assertNotIn(note, receipt["output"])

    def test_cli_selector_beats_empty_losing_profile_provider(self):
        agent = "n06-cli-precedence"
        losing_provider = "ollama"
        losing_model = "losing-profile-model"
        system_note = "N06-CLI-OVERRIDE-INSTRUCTIONS-4F19"
        prompt = "CLI selector precedence prompt A77C"

        with SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
            # This profile value is deliberately unsupported for swarm. CLI
            # selection must replace it rather than making preflight check it.
            write_profile(fx, agent, provider=losing_provider, model=losing_model,
                          system=f"{system_note}\n")
            roster = write_roster(fx, "cli-precedence.js", [
                {"agent": agent, "prompt": prompt},
            ])
            result = fx.run(
                "swarm", "--json", "--concurrency", "1",
                "--provider", SELECTOR, roster.name,
            )
            self.assert_receipts(fx, result, {"w01": (agent, MODEL)})
            self.assertEqual(fx.gets, 1)
            self.assertEqual(fx.posts, 1)
            self.assertEqual(fx.active, 0)
            self.assertEqual(len(fx.requests), 1)
            body = fx.requests[0]
            self.assert_wire_model(body, MODEL)
            text = wire_text(body)
            self.assertIn(prompt, text)
            self.assertIn(system_note, text)
            self.assertNotIn(losing_model, text)

    def test_cli_provider_is_only_a_roster_fallback(self):
        with SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
            roster = write_roster(fx, 'winning-roster.js', [
                {'agent': 'developer', 'prompt': 'winning roster selector', 'model': SELECTOR},
            ])
            result = fx.run('swarm', '--json', '--provider=ollama:fixture', roster.name)
            self.assert_receipts(fx, result, {'w01': ('developer', MODEL)})
            self.assertEqual((fx.gets, fx.posts), (1, 1))
        with SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
            roster = write_roster(fx, 'losing-roster.js', [
                {'agent': 'developer', 'prompt': 'this row has no override'},
            ])
            result = fx.run('swarm', '--json', '--provider=ollama:fixture', roster.name)
            self.assert_rejected_before_traffic(fx, result, 'unsupported effective override')

    def test_manifest_and_cli_selectors_outrank_losing_profile_values(self):
        agent = "n06-selector-precedence"
        losing_provider = "ollama"
        losing_model = "losing-profile-model"
        system_note = "N06-SELECTOR-OVERRIDE-INSTRUCTIONS-2B8A"
        manifest_prompt = "manifest overriding prompt 1C4F"
        cli_prompt = "CLI overriding prompt 8E70"

        with SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
            write_profile(fx, agent, provider=losing_provider, model=losing_model,
                          system=f"{system_note}\n")
            roster = write_roster(fx, "selector-precedence.js", [
                {
                    "agent": agent,
                    "prompt": manifest_prompt,
                    "model": f"chatgpt:{MANIFEST_MODEL}",
                },
                {"agent": agent, "prompt": cli_prompt},
            ])
            result = fx.run(
                "swarm", "--json", "--concurrency", "1",
                "--provider", SELECTOR, roster.name,
            )
            self.assert_receipts(fx, result, {
                "w01": (agent, MANIFEST_MODEL),
                "w02": (agent, MODEL),
            })
            self.assertEqual(fx.gets, 1)
            self.assertEqual(fx.posts, 2)
            self.assertEqual(fx.active, 0)
            self.assertEqual(len(fx.requests), 2)

            texts = [wire_text(body) for body in fx.requests]
            for prompt, expected_model in (
                (manifest_prompt, MANIFEST_MODEL),
                (cli_prompt, MODEL),
            ):
                found = [i for i, text in enumerate(texts) if prompt in text]
                self.assertEqual(len(found), 1, (prompt, texts))
                body = fx.requests[found[0]]
                self.assert_wire_model(body, expected_model)
                self.assertIn(system_note, texts[found[0]])
                self.assertNotIn(losing_model, texts[found[0]])

    def test_profile_model_outranks_global_config_model(self):
        agent = "n06-profile-precedence"
        system_note = "N06-PROFILE-PRECEDENCE-INSTRUCTIONS-6D42"
        prompt = "profile model precedence prompt F105"

        with SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
            write_profile(fx, agent, provider="chatgpt", model=MANIFEST_MODEL,
                          system=f"{system_note}\n")
            roster = write_roster(fx, "profile-precedence.js", [
                {"agent": agent, "prompt": prompt},
            ])
            result = fx.run("swarm", "--json", roster.name)
            self.assert_receipts(fx, result, {"w01": (agent, MANIFEST_MODEL)})
            self.assertEqual(fx.gets, 1)
            self.assertEqual(fx.posts, 1)
            self.assertEqual(fx.active, 0)
            self.assertEqual(len(fx.requests), 1)
            body = fx.requests[0]
            self.assert_wire_model(body, MANIFEST_MODEL)
            text = wire_text(body)
            self.assertIn(prompt, text)
            self.assertIn(system_note, text)

    def test_provider_ceiling_fails_closed_before_discovery(self):
        with SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
            original = fx.config.read_text(encoding="utf-8")
            write_profile(fx, "n06-ceiling", provider="chatgpt", model=MODEL)
            roster = write_roster(fx, "ceiling.js", [
                {"agent": "n06-ceiling", "prompt": "resolved through profile"},
                {"agent": "developer", "prompt": "winning manifest override", "model": SELECTOR},
            ])
            for policy, invocations in (
                (f"[{MANIFEST_MODEL}]", [
                    ("@developer", "fallback default should be denied"),
                    ("-p", SELECTOR, "explicit model should be denied"),
                    (roster.name,),
                ]),
                (f"[{MODEL}]", [("-p", SELECTOR, "nonempty even if matching")]),
                ("true", [("invalid scalar policy",)]),
            ):
                fx.config.write_text(original.replace(
                    f"    model: {MODEL}\n",
                    f"    model: {MODEL}\n    ALLOWED_MODELS: {policy}\n",
                ), encoding="utf-8")
                for args in invocations:
                    with self.subTest(policy=policy, args=args):
                        result = fx.run("swarm", "--json", *args)
                        self.assert_rejected_before_traffic(fx, result, "provider ceiling")
                        self.assertIn(b"providers.chatgpt.allowed_models", result.stderr)

    def test_unset_provider_ceiling_does_not_block(self):
        for policy in ("null", "[]"):
            with self.subTest(policy=policy), SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
                original = fx.config.read_text(encoding="utf-8")
                fx.config.write_text(original.replace(
                    f"    model: {MODEL}\n",
                    f"    model: {MODEL}\n    allowed_models: {policy}\n"
                    "  ollama: {allowed_models: [fixture-only]}\n",
                ), encoding="utf-8")
                result = fx.run("swarm", "--json", "no active ChatGPT ceiling")
                self.assert_receipts(fx, result, {"w01": ("developer", MODEL)})
                self.assertEqual((fx.gets, fx.posts), (1, 1))

    def test_fallback_preferences_supply_provider_model_and_turn_limit(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                def reply(body, index):
                    if any(item.get("type") == "function_call_output" for item in body["input"]):
                        return REPLY
                    return tool("board_post", "fallback_turn", {"message": "synthetic board message"})

                with SwarmFixture(BINARY, reply) as fx:
                    folder = fx.config.parent / "agents" / "developer"
                    instructions = "legacy fallback instructions" if legacy else "You are a developer agent focused on implementing code changes"
                    if legacy:
                        folder.mkdir(parents=True)
                        (folder / "system.md").write_text(instructions, encoding="utf-8")
                    self.assertFalse((folder / "agent.yaml").exists())
                    original = fx.config.read_text(encoding="utf-8")
                    fx.config.write_text(original.replace(
                        "default_provider: chatgpt\n", "default_provider: ollama\n",
                    ) + (
                        "agents:\n"
                        f"  use_builtin: {str(not legacy).lower()}\n"
                        "  preferences:\n"
                        "    developer:\n"
                        "      provider: chatgpt\n"
                        f"      model: {MANIFEST_MODEL}\n"
                        "      max_turns: 1\n"
                    ), encoding="utf-8")
                    result = fx.run("swarm", "--json", "@developer", "preference turn cap")
                    self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
                    self.assertEqual(list(map(json.loads, result.stdout.splitlines())), [dict(
                        id="w01", agent="developer", provider="chatgpt", model=MANIFEST_MODEL,
                        error="swarm max-turns exceeded",
                    )])
                    self.assertEqual((fx.gets, fx.posts), (1, 1))
                    result = fx.run("swarm", "--json", "--max-turns=2", "@developer", "CLI cap override")
                    self.assert_receipts(fx, result, {"w01": ("developer", MANIFEST_MODEL)})
                    self.assertEqual((fx.gets, fx.posts), (2, 3))
                    for body in fx.requests:
                        self.assert_wire_model(body, MANIFEST_MODEL)
                        self.assertIn(instructions, wire_text(body))

    def test_fallback_preferences_reject_nonmatching_policy(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy), SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
                if legacy:
                    folder = fx.config.parent / "agents" / "developer"
                    folder.mkdir(parents=True)
                    (folder / "system.md").write_text("legacy instructions", encoding="utf-8")
                with fx.config.open("a", encoding="utf-8") as config:
                    config.write("agents: {preferences: {developer: {allowed_models: ['ollama:*']}}}\n")
                result = fx.run("swarm", "--json", "-p", SELECTOR, "@developer", "reject unported policy")
                self.assert_rejected_before_traffic(fx, result, "fallback unsupported policy")
                self.assertTrue(b"allowed_models" in result.stderr or b"unsupported policy in selected agent preferences" in result.stderr, result.stderr)

    def test_builtin_disabled_does_not_replace_missing_manifest(self):
        with SwarmFixture(BINARY, lambda body, index: REPLY) as fx:
            with fx.config.open("a", encoding="utf-8") as config:
                config.write("agents: {use_builtin: false}\n")
            result = fx.run("swarm", "--json", "@developer", "missing developer manifest")
            self.assert_rejected_before_traffic(fx, result, "builtins disabled")
            self.assertIn(b"builtin agents disabled", result.stderr)
            write_profile(fx, "developer", system="explicitly installed instructions")
            result = fx.run("swarm", "--json", "@developer", "installed developer manifest")
            self.assert_receipts(fx, result, {"w01": ("developer", MODEL)})
            self.assertEqual((fx.gets, fx.posts), (1, 1))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    BINARY = sys.argv[1]
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])
