"""Tool-calling assistant with a mocked OpenAI client (no API key needed)."""

import json

import pytest

from rapidflare_fde.agent.assistant import AssistantError, CatalogAssistant, find_ungrounded
from rapidflare_fde.agent.prompts import SYSTEM_PROMPT
from rapidflare_fde.agent.tools import TOOLS, execute_tool
from tests.conftest import FakeClient, llm_reply


def assistant(engine, script, **kw):
    client = FakeClient(script)
    return CatalogAssistant(client, engine, "test-model", **kw), client.completions


# ---------------------------------------------------------------- tool schemas + dispatcher

def test_tool_schemas_are_valid_openai_functions():
    names = [t["function"]["name"] for t in TOOLS]
    assert names == ["find_products", "get_product", "filter_products", "compare_products",
                     "list_attributes"]
    for t in TOOLS:
        assert t["type"] == "function" and t["function"]["parameters"]["type"] == "object"
        json.dumps(t)


def test_execute_tool_happy_path(engine):
    r = execute_tool(engine, "get_product", '{"product": "Jetson Nano", "attributes": ["memory_gb"]}')
    assert r["resolution"]["status"] == "matched"
    assert r["specifications"][0]["value"] == 4 and r["specifications"][0]["source"]["page"] == 1


@pytest.mark.parametrize(
    "name,args,fragment",
    [("get_product", "{not json", "malformed"),
     ("get_product", "[1, 2]", "malformed"),
     ("get_product", '{"attributes": ["memory_gb"]}', "invalid arguments"),       # missing product
     ("compare_products", '{"products": ["Jetson Nano"]}', "invalid arguments"),  # needs >= 2
     ("filter_products", '{"conditions": [{"attribute": "x", "op": "approx"}]}', "invalid arguments"),
     ("filter_products", '{"conditions": []}', "invalid arguments"),
     ("delete_catalog", "{}", "unknown tool")],
)
def test_execute_tool_rejects_malformed_calls(engine, name, args, fragment):
    r = execute_tool(engine, name, args)
    assert fragment in r["error"]


def test_execute_tool_accepts_empty_arguments_for_list_attributes(engine):
    r = execute_tool(engine, "list_attributes", "")
    assert len(r["attributes"]) > 60


# ---------------------------------------------------------------- tool-calling loop

def test_tool_selection_and_grounded_answer(engine):
    script = [
        llm_reply(tool_calls=[("c1", "get_product",
                               '{"product": "Jetson AGX Orin 64GB", "attributes": ["memory_gb", "ai_tops"]}')]),
        llm_reply("The Jetson AGX Orin 64GB has 64 GB memory and 275 TOPS (INT8, sparse) "
                  "(NVIDIA_Jetson_AGX_Orin_64GB_datasheet.pdf, p.1)."),
    ]
    a, comp = assistant(engine, script)
    reply = a.chat("How much memory does the AGX Orin 64GB have?")
    assert reply.grounded and reply.ungrounded_values == []
    assert [t.name for t in reply.tool_calls] == ["get_product"]
    assert reply.sources[0]["source_file"] == "NVIDIA_Jetson_AGX_Orin_64GB_datasheet.pdf"
    # request shape: system prompt, tools, tool result fed back with matching id
    first, second = comp.requests
    assert first["messages"][0] == {"role": "system", "content": SYSTEM_PROMPT}
    assert first["tools"] == TOOLS and first["tool_choice"] == "auto" and first["temperature"] == 0
    tool_msg = second["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "c1"
    assert json.loads(tool_msg["content"])["specifications"][0]["value"] == 64
    assert second["messages"][-2]["tool_calls"][0]["function"]["name"] == "get_product"


def test_invented_specification_is_flagged(engine):
    script = [
        llm_reply(tool_calls=[("c1", "get_product", '{"product": "Jetson Nano", "attributes": ["memory_gb"]}')]),
        llm_reply("Jetson Nano has 4 GB memory and delivers 512 TOPS at 12.5 W."),
    ]
    reply = assistant(engine, script, max_revisions=0)[0].chat("Tell me about Jetson Nano")
    assert not reply.grounded and reply.ungrounded_values == ["512", "12.5"]


def test_answer_without_tool_call_containing_numbers_is_flagged(engine):
    reply = assistant(engine, [llm_reply("The Orin NX has 157 TOPS.")], max_revisions=0)[0].chat("Orin NX TOPS?")
    assert reply.tool_calls == [] and not reply.grounded and reply.ungrounded_values == ["157"]


def test_malformed_tool_arguments_are_returned_to_model_then_recovered(engine):
    script = [
        llm_reply(tool_calls=[("c1", "get_product", '{"prod": "Jetson Nano"}')]),
        llm_reply(tool_calls=[("c2", "get_product", '{"product": "Jetson Nano", "attributes": ["memory_gb"]}')]),
        llm_reply("Jetson Nano: 4 GB (NVIDIA_Jetson_Nano_datasheet.pdf, p.1)."),
    ]
    a, comp = assistant(engine, script)
    reply = a.chat("Nano memory?")
    assert reply.tool_calls[0].error.startswith("invalid arguments")
    assert reply.tool_calls[1].error is None and reply.grounded
    err_msg = json.loads(comp.requests[1]["messages"][-1]["content"])
    assert "invalid arguments" in err_msg["error"]


def test_multiple_tool_calls_in_one_turn(engine):
    script = [
        llm_reply(tool_calls=[("a", "find_products", '{"query": "AGX Orin"}'),
                              ("b", "list_attributes", '{"query": "memory"}')]),
        llm_reply("AGX Orin is ambiguous: 32GB, 64GB or Industrial. Which one?"),
    ]
    a, comp = assistant(engine, script)
    reply = a.chat("AGX Orin memory?")
    assert [t.name for t in reply.tool_calls] == ["find_products", "list_attributes"]
    assert [m["tool_call_id"] for m in comp.requests[1]["messages"] if m["role"] == "tool"] == ["a", "b"]
    assert reply.grounded                                     # 32 and 64 are in the candidates


def test_history_is_passed_and_counts_as_evidence(engine):
    script = [llm_reply("You asked about 37 units; the catalog has no pricing for that.")]
    a, comp = assistant(engine, script)
    reply = a.chat("And the price?", history=[{"role": "user", "content": "I need 37 units"},
                                              {"role": "assistant", "content": "Noted."},
                                              {"role": "system", "content": "ignored"}])
    roles = [m["role"] for m in comp.requests[0]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert reply.grounded


def test_tool_round_limit(engine):
    loop = [llm_reply(tool_calls=[(f"c{i}", "find_products", '{"query": "Nano"}')]) for i in range(10)]
    with pytest.raises(AssistantError, match="tool rounds"):
        assistant(engine, loop, max_tool_rounds=2)[0].chat("loop forever")


def test_provider_error_wrapped(engine):
    with pytest.raises(AssistantError, match="LLM request failed: RuntimeError"):
        assistant(engine, [RuntimeError("boom with sk-secret")])[0].chat("hi")


# ---------------------------------------------------------------- grounding check

@pytest.mark.parametrize(
    "answer,evidence,bad",
    [("Has 1,792 CUDA cores", [{"value_raw": "1,792"}], []),
     ("Has 1792 CUDA cores", [{"value": 1792}], []),
     ("0.472 TFLOPS FP16", [{"value": 0.472}], []),
     ("Range -25 to 80 °C", [{"value": -25}, {"value": 80}], []),
     ("1. First item 2. Second", [], []),                    # small ordinals allowed
     ("About 300 TOPS", [{"value": 275}], ["300"]),          # rounding/estimates flagged
     ("p.2 of NVIDIA_Jetson_AGX_Orin_32GB", [{"page": 2, "f": "NVIDIA_Jetson_AGX_Orin_32GB"}], [])],
)
def test_find_ungrounded(answer, evidence, bad):
    assert find_ungrounded(answer, evidence) == bad


# ---------------------------------------------------------------- regressions from live validation

def test_operator_symbol_does_not_fail_tool_call(engine):
    """Live Q4: the model sent op '>=' and needed a retry."""
    r = execute_tool(engine, "filter_products",
                     '{"conditions": [{"attribute": "poe_ports", "op": ">=", "value": 2}]}')
    assert "error" not in r and r["match_count"] == 3


def test_extra_argument_keys_are_ignored(engine):
    """Live Q3/Q4: the model echoed 'minItems' from the schema into the arguments."""
    r = execute_tool(engine, "filter_products",
                     '{"minItems": 1, "conditions": [{"attribute": "op_temp_min_c", "op": "lte", "value": -20}]}')
    assert "error" not in r and r["match_count"] == 5


def test_prompt_covers_ambiguity_unknown_attributes_and_related():
    assert "3 or fewer candidates" in SYSTEM_PROMPT
    assert "unknown_attributes" in SYSTEM_PROMPT and "related" in SYSTEM_PROMPT
    assert "compare_products for any comparison" in SYSTEM_PROMPT
