"""Product-aware grounding and comparison-completeness checks.

Tool results are produced by the real query engine over the committed catalog, so the
evidence structure is exactly what the model sees.
"""

import json
from pathlib import Path

import pytest

from rapidflare_fde.agent.assistant import CatalogAssistant
from rapidflare_fde.agent.grounding import GroundingChecker, footnote, revision_request, segment_answer
from rapidflare_fde.agent.tools import execute_tool
from tests.conftest import FakeClient, llm_reply

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "live_run_2026-12-10_q1_q2.json"


@pytest.fixture(scope="module")
def checker(engine):
    return GroundingChecker(engine)


def call(engine, name, **args):
    return (name, args, execute_tool(engine, name, args))


def kinds(report):
    return sorted((u.product_id, u.claim, u.kind) for u in report.unsupported)


# ---------------------------------------------------------------- recorded live failures

def test_live_q1_cross_product_cpu_claim_detected(checker):
    """Live run: 'Cortex-A78AE' attributed to the Orin Nano Super DK (only the module states it)."""
    q1 = json.loads(FIXTURE.read_text())["results"][0]
    tools = [(t["name"], t["arguments"], t["result"]) for t in q1["tool_calls"]]
    report = checker.check(q1["answer"], tools, q1["question"])
    assert kinds(report) == [("nvidia-jetson-orin-nano-super-developer-kit", "Cortex-A78AE", "term")]


def test_live_q2_omitted_super_values_detected(checker):
    q2 = json.loads(FIXTURE.read_text())["results"][1]
    tools = [(t["name"], t["arguments"], t["result"]) for t in q2["tool_calls"]]
    report = checker.check(q2["answer"], tools, q2["question"])
    assert report.unsupported == []
    assert sorted((o.product_id, o.attribute, o.expect) for o in report.omitted) == [
        ("nvidia-jetson-agx-orin-32gb", "ai_tops_super", "241"),
        ("nvidia-jetson-agx-orin-32gb", "power_super_max_w", "60")]


# ---------------------------------------------------------------- CPU / memory / feature / numbers

ORIN_NANO_BOTH = None


def both_orin_nano(engine):
    return [call(engine, "get_product", product="nvidia-jetson-orin-nano-8gb"),
            call(engine, "get_product", product="nvidia-jetson-orin-nano-super-developer-kit")]


def test_cpu_type_supported_for_module_only(checker, engine):
    ok = ("### NVIDIA Jetson Orin Nano 8GB\n- CPU: 6 cores (Cortex-A78AE)\n"
          "### NVIDIA Jetson Orin Nano Super Developer Kit\n- CPU cores: 6\n")
    assert checker.check(ok, both_orin_nano(engine)).ok
    bad = ok + "- CPU type: Cortex-A78AE\n"
    assert kinds(checker.check(bad, both_orin_nano(engine))) == [
        ("nvidia-jetson-orin-nano-super-developer-kit", "Cortex-A78AE", "term")]


def test_module_value_not_transferred_to_devkit_numbers(checker, engine):
    text = "### NVIDIA Jetson Orin Nano Super Developer Kit\n- Max junction temperature: 105 °C\n"
    assert kinds(checker.check(text, both_orin_nano(engine))) == [
        ("nvidia-jetson-orin-nano-super-developer-kit", "105", "number")]


def test_memory_type_claims(checker, engine):
    tools = [call(engine, "get_product", product="Jetson Nano")]
    assert checker.check("**Jetson Nano**: 4 GB LPDDR4", tools).ok
    rep = checker.check("**Jetson Nano**: 4 GB LPDDR5X", tools)
    assert kinds(rep) == [("nvidia-jetson-nano", "LPDDR5X", "term")]
    rep = checker.check("**Jetson Nano**: 4 GB LPDDR4x", tools)       # LPDDR4 != LPDDR4x
    assert kinds(rep) == [("nvidia-jetson-nano", "LPDDR4x", "term")]


@pytest.mark.parametrize("claim,feature", [("Supports HDMI output.", "HDMI"),
                                           ("Has Wi-Fi and Bluetooth.", "Wi-Fi"),
                                           ("Offers 5G cellular.", "5G"),
                                           ("Includes 2 CAN ports.", "CAN"),
                                           ("Provides PoE.", "PoE")])
def test_unsupported_connectivity_features_on_module(checker, engine, claim, feature):
    tools = [call(engine, "get_product", product="Jetson AGX Orin 64GB")]
    rep = checker.check(f"### NVIDIA Jetson AGX Orin 64GB\n- {claim}\n", tools)
    assert any(u.claim == feature and u.product_id == "nvidia-jetson-agx-orin-64gb" for u in rep.unsupported)


def test_supported_connectivity_features_on_partner_system(checker, engine):
    tools = [call(engine, "get_product", product="Seeed J2012")]
    text = ("### Seeed Studio reComputer Industrial J2012\n- HDMI, Wi-Fi/Bluetooth, 5G, CAN, "
            "1 PoE port (802.3af), 2 Ethernet ports, IP40, Fanless, JetPack 5.1.3\n")
    assert checker.check(text, tools).unsupported == []


def test_cpu_claim_with_wrong_core_name(checker, engine):
    tools = [call(engine, "get_product", product="Jetson AGX Xavier 32GB")]
    assert kinds(checker.check("**Jetson AGX Xavier 32GB** uses an 8-core Cortex-A78AE CPU.", tools)) == [
        ("nvidia-jetson-agx-xavier-32gb", "Cortex-A78AE", "term")]
    assert checker.check("**Jetson AGX Xavier 32GB** uses an 8-core Carmel CPU.", tools).ok


def test_not_stated_lines_are_not_claims(checker, engine):
    tools = [call(engine, "get_product", product="Jetson AGX Orin 64GB", attributes=["connectivity"])]
    text = "### NVIDIA Jetson AGX Orin 64GB\n- HDMI, Wi-Fi and PoE: not stated in the datasheet.\n"
    assert checker.check(text, tools).unsupported == []


def test_citation_must_belong_to_product(checker, engine):
    text = ("### NVIDIA Jetson Orin Nano Super Developer Kit\n"
            "- 8 GB (NVIDIA_Jetson_Orin_Nano_8GB_datasheet.pdf, p. 1)\n")
    assert kinds(checker.check(text, both_orin_nano(engine))) == [
        ("nvidia-jetson-orin-nano-super-developer-kit", "NVIDIA_Jetson_Orin_Nano_8GB_datasheet.pdf",
         "citation")]


def test_common_words_are_not_terms(checker, engine):
    tools = [call(engine, "get_product", product="Jetson Nano")]
    assert checker.check("**Jetson Nano**: within reach for desktop prototyping; it can run AI.", tools).ok


# ---------------------------------------------------------------- tables and scoping

COMPARE_TABLE = """| Attribute | Jetson AGX Orin 64GB | Jetson AGX Orin 32GB |
|---|---|---|
| AI performance | 275 TOPS (INT8, sparse) | 200 TOPS (INT8, sparse) |
| AI performance (Super mode) | not stated | 241 TOPS |
| Memory | 64 GB | 32 GB |
| Max power | 60 W | 40 W |
| Max power (Super mode) | not stated | 60 W |
"""


def compare_tools(engine):
    return [call(engine, "compare_products", products=["Jetson AGX Orin 64GB", "Jetson AGX Orin 32GB"],
                 attributes=["ai_tops", "memory_gb", "power_max_w"])]


def test_complete_comparison_passes(checker, engine):
    report = checker.check(COMPARE_TABLE, compare_tools(engine))
    assert report.ok, (report.unsupported, report.omitted)


def test_swapped_columns_are_detected(checker, engine):
    swapped = COMPARE_TABLE.replace("| 64 GB | 32 GB |", "| 32 GB | 64 GB |")
    rep = checker.check(swapped, compare_tools(engine))
    assert ("nvidia-jetson-agx-orin-32gb", "64", "number") in kinds(rep)


def test_comparison_missing_super_values_is_incomplete(checker, engine):
    partial = "\n".join(l for l in COMPARE_TABLE.splitlines() if "Super" not in l)
    rep = checker.check(partial, compare_tools(engine))
    assert sorted((o.attribute, o.expect) for o in rep.omitted) == [("ai_tops_super", "241"),
                                                                   ("power_super_max_w", "60")]


def test_comparison_missing_tops_precision_is_incomplete(checker, engine):
    no_basis = COMPARE_TABLE.replace(" (INT8, sparse)", "")
    rep = checker.check(no_basis, compare_tools(engine))
    assert {(o.product_id, o.expect) for o in rep.omitted} >= {
        ("nvidia-jetson-agx-orin-64gb", "INT8"), ("nvidia-jetson-agx-orin-64gb", "sparse"),
        ("nvidia-jetson-agx-orin-32gb", "INT8"), ("nvidia-jetson-agx-orin-32gb", "sparse")}


def test_unrequested_values_not_required(checker, engine):
    """A full get_product dump does not require every value to be repeated."""
    tools = [call(engine, "get_product", product="Jetson Nano")]
    assert checker.check("**Jetson Nano** has 4 GB memory.", tools).omitted == []


def test_row_oriented_tables(checker, engine):
    tools = [call(engine, "filter_products", conditions=[{"attribute": "poe_ports", "op": "gte", "value": 2}])]
    good = ("| Product | PoE ports |\n|---|---|\n| Aetina AIB-MN33-S1 | 2 |\n"
            "| Neousys NRU-120S | 4 |\n| Vecow EAC-2100 | 2 |\n")
    assert checker.check(good, tools).ok
    bad = good.replace("| Neousys NRU-120S | 4 |", "| Neousys NRU-120S | 6 |")
    assert ("neousys-nru-120s", "6", "number") in kinds(checker.check(bad, tools))


def test_segmentation_scopes(checker):
    segs = segment_answer("### NVIDIA Jetson Nano\n- 4 GB\n### Not Stated\n- Jetson TX2 8 GB\n"
                          "Intro line without product\n", checker.names)
    assert [(s.scope, s.text.strip()) for s in segs] == [(frozenset({"nvidia-jetson-nano"}), "- 4 GB")]


# ---------------------------------------------------------------- revision loop

def test_revision_fixes_cross_product_claim(engine):
    script = [
        llm_reply(tool_calls=[("a", "get_product", '{"product": "nvidia-jetson-orin-nano-super-developer-kit"}')]),
        llm_reply("### NVIDIA Jetson Orin Nano Super Developer Kit\n- CPU: 6 cores (Cortex-A78AE)"),
        llm_reply("### NVIDIA Jetson Orin Nano Super Developer Kit\n- CPU: 6 cores; CPU type not stated."),
    ]
    client = FakeClient(script)
    reply = CatalogAssistant(client, engine, "m").chat("Orin Nano dev kit CPU?")
    assert reply.revised and reply.grounded and reply.unsupported_claims == []
    assert "Cortex-A78AE" in reply.draft_answer and "Cortex-A78AE" not in reply.answer
    revision = client.completions.requests[-1]
    assert revision["tool_choice"] == "none"
    assert "Cortex-A78AE" in revision["messages"][-1]["content"]


def test_revision_adds_omitted_super_values(engine):
    tool_args = json.dumps({"products": ["Jetson AGX Orin 64GB", "Jetson AGX Orin 32GB"],
                            "attributes": ["ai_tops", "memory_gb", "power_max_w"]})
    partial = "\n".join(l for l in COMPARE_TABLE.splitlines() if "Super" not in l)
    script = [llm_reply(tool_calls=[("a", "compare_products", tool_args)]),
              llm_reply(partial), llm_reply(COMPARE_TABLE)]
    reply = CatalogAssistant(FakeClient(script), engine, "m").chat("Compare AGX Orin 64GB vs 32GB")
    assert reply.revised and reply.omitted_values == [] and "241" in reply.answer


def test_unfixed_problems_get_deterministic_footnote(engine):
    tool_args = json.dumps({"products": ["Jetson AGX Orin 64GB", "Jetson AGX Orin 32GB"],
                            "attributes": ["ai_tops"]})
    bad = ("| Attribute | Jetson AGX Orin 64GB | Jetson AGX Orin 32GB |\n|---|---|---|\n"
           "| TOPS | 275 TOPS (INT8, sparse) | 200 TOPS (INT8, sparse) |\n")
    script = [llm_reply(tool_calls=[("a", "compare_products", tool_args)]), llm_reply(bad), llm_reply(bad)]
    reply = CatalogAssistant(FakeClient(script), engine, "m").chat("compare")
    assert reply.revised and reply.grounded            # nothing invented ...
    assert reply.omitted_values == [{"product_id": "nvidia-jetson-agx-orin-32gb",
                                     "attribute": "ai_tops_super", "mode": "super", "value": "241"}]
    assert "Also returned by the catalog" in reply.answer and "241" in reply.answer  # ... but completed


def test_clean_answer_is_not_revised(engine):
    script = [llm_reply(tool_calls=[("a", "get_product", '{"product": "Jetson Nano", "attributes": ["memory_gb"]}')]),
              llm_reply("**Jetson Nano**: 4 GB (NVIDIA_Jetson_Nano_datasheet.pdf, p. 1).")]
    client = FakeClient(script)
    reply = CatalogAssistant(client, engine, "m").chat("Nano memory?")
    assert not reply.revised and reply.grounded and len(client.completions.requests) == 2


def test_revision_and_footnote_text(checker, engine):
    report = checker.check("### NVIDIA Jetson Orin Nano Super Developer Kit\n- Cortex-A78AE\n",
                           both_orin_nano(engine))
    assert "Never move a value from one product to another" in revision_request(report)
    assert "could not be verified" in footnote(report)


def test_unspecified_wording_is_negation(checker, engine):
    """Live run 3: 'unspecified connectivity attributes (e.g., Ethernet ports, USB ports)' was a false positive."""
    tools = [call(engine, "get_product", product="Jetson AGX Orin 64GB", attributes=["connectivity"])]
    text = ("### NVIDIA Jetson AGX Orin 64GB\n"
            "- The module has unspecified connectivity attributes (e.g., Ethernet ports, USB ports).\n"
            "- USB and Ethernet details are missing from the datasheet.\n")
    assert checker.check(text, tools).unsupported == []


def test_footnote_has_units_and_single_mode_label(checker, engine):
    partial = "\n".join(l for l in COMPARE_TABLE.splitlines() if "Super" not in l)
    note = footnote(checker.check(partial, compare_tools(engine)))
    assert "Max AI performance (super mode): 241 TOPS" in note
    assert "(Super mode) (Super mode)" not in note and "(super mode) (Super mode)" not in note
