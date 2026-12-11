"""Inner DOT values survive the selected engine parser and an inert shell run."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
er = pytest.importorskip("wiki_weaver.engine_runner")
parse_dot = pytest.importorskip("amplifier_module_loop_pipeline.dot_parser").parse_dot
validate_or_raise = pytest.importorskip(
    "amplifier_module_loop_pipeline.validation"
).validate_or_raise

from wiki_weaver.lib import touched_manifest_path
from wiki_weaver.policy import load_policy


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(er, "resolve_model", lambda provider, spec: "test-model")

    def make(name):
        root = tmp_path / name
        wiki = root / "wiki"
        policy_dir = wiki / ".wiki" / "policy"
        policy_dir.mkdir(parents=True)
        for filename in ("schema.md", "convergence-rubric.md", "validator.yaml"):
            (policy_dir / filename).write_text("", encoding="utf-8")
        source = root / "source.md"
        source.write_text("Synthetic source\n", encoding="utf-8")
        # Every generated Python command runs only this argument recorder.
        script = root / "capture.py"
        script.write_text(
            "import json, sys\nprint(json.dumps(sys.argv[1:], ensure_ascii=False))\n",
            encoding="utf-8",
        )
        for attr in (
            "VALIDATE_PY",
            "NORMALIZE_PY",
            "FOOTNOTES_PY",
            "NORMALIZE_UNICODE_PY",
        ):
            monkeypatch.setattr(er, attr, script)
        # Also exercise the interpreter argument, not just script/wiki paths.
        executable = root / "python ' runner"
        executable.symlink_to(sys.executable)
        monkeypatch.setattr(sys, "executable", str(executable))
        return source, wiki, load_policy(wiki)

    return make


def _run(command):
    """Run only the synthetic recorder or built-in manifest operations."""
    return subprocess.run(
        command, shell=True, check=True, capture_output=True, text=True, timeout=10
    ).stdout


@pytest.mark.parametrize(
    "name",
    [
        "ordinary",
        "with spaces",
        "single'quote",
        'double"quote',
        r"back\slash",
        "$dollar $(printf substituted); value",
        "line\nbreak",
        "知识",
        "all ' \" \\q $dollar\n雪",
        "$wiki_dir-$source_path-$normalize_cmd-$max_cycles-$source_id",
    ],
)
def test_builtin_inner_dot_round_trip(inputs, name):
    source, wiki, policy = inputs(name)
    graph = parse_dot(er.build_dot(source, wiki, policy, source_id=7))
    validate_or_raise(graph)
    prompt = graph.nodes["ingest"].prompt
    assert f"Source to integrate: {source}\n" in prompt
    assert f"Wiki directory: {wiki}\n" in prompt
    assert (
        f"Schema (the page contract you MUST follow): {policy.schema_path}\n" in prompt
    )
    assert str(wiki / ".ai" / "validation.md") in prompt
    manifest = touched_manifest_path(wiki)
    assert f"read {manifest} first." in graph.nodes["assess"].prompt
    assert str(policy.convergence_rubric_path) in graph.nodes["assess"].prompt
    assert shlex.quote(str(manifest)) not in prompt or str(manifest) == shlex.quote(
        str(manifest)
    )

    for node in ("normalize", "footnotes", "normalize_unicode", "validate"):
        args = json.loads(_run(graph.nodes[node].attrs["tool_command"]))
        expected = [str(wiki)]
        if node == "validate":
            expected += [
                "--out",
                str(wiki / ".ai" / "validation.md"),
                "--config",
                str(policy.validator_config_path),
            ]
        assert args == expected

    manifest.parent.mkdir(exist_ok=True)
    manifest.write_text("page.md\n", encoding="utf-8")
    _run(graph.nodes["gate_ingest"].attrs["tool_command"])
    _run(graph.nodes["clear_manifest"].attrs["tool_command"])
    assert not manifest.exists()
    _run(graph.nodes["clear_manifest"].attrs["tool_command"])  # idempotent
    assert (
        subprocess.run(
            graph.nodes["gate_ingest"].attrs["tool_command"],
            shell=True,
            check=False,
            timeout=10,
        ).returncode
        != 0
    )


def test_custom_inner_dot_contexts_and_single_pass(inputs):
    source, wiki, policy = inputs("custom ' \" \\q $wiki_dir\n雪")
    override = wiki / ".wiki" / "policy" / "inner.dot"
    override.write_text(
        r"""digraph custom {
    // tool_command="$wiki_dir" and $source_path are documentation, not attributes.
    /* "$source_path" tool_command="$touched_manifest" */
    start [shape=Mdiamond]
    inspect [
        prompt="$source_path\n$wiki_dir\n$touched_manifest\n$source_id\n$rubric_path\n$source_path_suffix\n$runtime",
        label="tool_command=\"$touched_manifest\""
    ]
    record [shape=parallelogram,
        tool_command = "$normalize_cmd $source_path $touched_manifest $schema_path $convergence_rubric $validation_report $source_id"
    ]
    done [shape=Msquare]
    start -> inspect -> record -> done
}""",
        encoding="utf-8",
    )
    policy = load_policy(wiki)
    source_id = "$source_path ' \" \\q $dollar\n雪"
    dot = er.build_dot(source, wiki, policy, source_id=source_id)
    graph = parse_dot(dot)
    validate_or_raise(graph)
    manifest = str(touched_manifest_path(wiki))
    assert graph.nodes["inspect"].prompt == "\n".join(
        [
            str(source),
            str(wiki),
            manifest,
            source_id,
            str(er.RUBRIC_PATH),
            "$source_path_suffix",
            "$runtime",
        ]
    )
    assert graph.nodes["inspect"].label == f'tool_command="{manifest}"'
    assert json.loads(_run(graph.nodes["record"].attrs["tool_command"])) == [
        str(wiki),
        str(source),
        manifest,
        str(policy.schema_path),
        str(policy.convergence_rubric_path),
        str(wiki / ".ai" / "validation.md"),
        source_id,
    ]
    assert '// tool_command="$wiki_dir"' in dot


@pytest.mark.parametrize(
    "suffix", [r"literal\nname", r"literal\tname", 'slash\\"quote']
)
def test_selected_engine_literal_escape_round_trip(inputs, suffix, request):
    source, wiki, policy = inputs(suffix)
    graph = parse_dot(er.build_dot(source, wiki, policy))
    assert json.loads(_run(graph.nodes["normalize"].attrs["tool_command"])) == [
        str(wiki)
    ]
    # Some engine revisions recursively decode escapes. Keep this limitation
    # visible without substituting a mock DOT decoder or changing engine code.
    probe = parse_dot(r'digraph probe { n [prompt="literal\\n\\t"] }')
    if probe.nodes["n"].prompt != r"literal\n\t" and suffix.startswith("literal"):
        request.applymarker(
            pytest.mark.xfail(
                strict=True,
                reason="selected engine DOT parser recursively decodes literal escapes",
            )
        )
    assert f"Source to integrate: {source}\n" in graph.nodes["ingest"].prompt


async def test_selected_engine_tool_handler_preserves_literal_data(inputs, tmp_path):
    from amplifier_module_loop_pipeline.context import PipelineContext
    from amplifier_module_loop_pipeline.handlers.tool import ToolHandler
    from amplifier_module_loop_pipeline.outcome import StageStatus

    source, wiki, policy = inputs("handler ' \" \\q $dollar $$ ${dollar}\n雪")
    graph = parse_dot(er.build_dot(source, wiki, policy))
    context = PipelineContext()
    context.set("dollar", "not-the-filename")
    context.set("context.target_dir", str(wiki))
    outcome = await ToolHandler().execute(
        graph.nodes["normalize"], context, graph, str(tmp_path / "logs")
    )
    assert outcome.status == StageStatus.SUCCESS, outcome.failure_reason
    assert json.loads(context.get("tool.output")) == [str(wiki)]
