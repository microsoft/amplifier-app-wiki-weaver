"""Inner DOT encoding checks, including known selected-engine limitations."""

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

from wiki_weaver.lib import touched_manifest_path  # noqa: E402
from wiki_weaver.policy import load_policy  # noqa: E402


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


@pytest.mark.parametrize("quote", ["", "'", '"'])
@pytest.mark.parametrize(
    "name",
    [
        "ordinary",
        "with spaces",
        "quotes ' \" \\q $dollar\n雪",
        r"literal\n\t $dollar $$ ${dollar}",
    ],
)
async def test_custom_prequoted_scalar_compatibility(inputs, tmp_path, quote, name):
    from amplifier_module_loop_pipeline.context import PipelineContext
    from amplifier_module_loop_pipeline.handlers.tool import ToolHandler
    from amplifier_module_loop_pipeline.outcome import StageStatus

    source, wiki, _ = inputs(name)
    manifest = touched_manifest_path(wiki)
    manifest.parent.mkdir(exist_ok=True)
    manifest.write_text("synthetic-page.md\n", encoding="utf-8")
    # The double-quoted variant becomes tool_command="test -s \"$...\""
    # in DOT, exactly as a custom template author would write it.
    command = f"test -s {quote}$touched_manifest{quote} && cat {quote}$touched_manifest{quote}"
    override = wiki / ".wiki" / "policy" / "inner.dot"
    override.write_text(
        "digraph custom {\n"
        "start [shape=Mdiamond]\n"
        f'read_manifest [shape=parallelogram, tool_command="{er._dot_escape_prompt(command)}"]\n'
        "done [shape=Msquare]\n"
        "start -> read_manifest -> done\n"
        "}\n",
        encoding="utf-8",
    )
    graph = parse_dot(er.build_dot(source, wiki, load_policy(wiki)))
    validate_or_raise(graph)
    if name == "ordinary":
        assert graph.nodes["read_manifest"].attrs["tool_command"] == command.replace(
            "$touched_manifest", str(manifest)
        )
    context = PipelineContext()
    context.set("dollar", "not-the-filename")
    outcome = await ToolHandler().execute(
        graph.nodes["read_manifest"], context, graph, str(tmp_path / "logs")
    )
    assert outcome.status == StageStatus.SUCCESS, outcome.failure_reason
    assert context.get("tool.output") == "synthetic-page.md\n"


@pytest.mark.parametrize("quote", ["", "'", '"'])
def test_custom_quoted_word_concatenation(inputs, quote):
    source, wiki, _ = inputs("word ' \" \\q $dollar\n雪")
    word = f"{quote}prefix:$source_path:suffix{quote}"
    command = f"$normalize_cmd {word} {quote}$source_id{quote}"
    override = wiki / ".wiki" / "policy" / "inner.dot"
    override.write_text(
        "digraph custom {\n"
        "start [shape=Mdiamond]\n"
        f'record [shape=parallelogram, tool_command="{er._dot_escape_prompt(command)}"]\n'
        "done [shape=Msquare]\n"
        "start -> record -> done\n"
        "}\n",
        encoding="utf-8",
    )
    graph = parse_dot(er.build_dot(source, wiki, load_policy(wiki), source_id=""))
    assert json.loads(_run(graph.nodes["record"].attrs["tool_command"])) == [
        str(wiki),
        f"prefix:{source}:suffix",
        "",
    ]


def test_escaped_custom_token_fails_loud(inputs):
    source, wiki, _ = inputs("escaped")
    override = wiki / ".wiki" / "policy" / "inner.dot"
    command = r"cat \$touched_manifest"
    override.write_text(
        f'digraph custom {{ n [tool_command="{er._dot_escape_prompt(command)}"] }}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Backslash-escaped inner template token"):
        er.build_dot(source, wiki, load_policy(wiki))


def test_custom_command_without_build_tokens_is_unchanged(inputs):
    source, wiki, _ = inputs("static")
    command = r'''printf '\\n\\t' "\"quoted\"" "$runtime"'''
    template = (
        f'digraph custom {{ n [tool_command="{er._dot_escape_prompt(command)}"] }}'
    )
    override = wiki / ".wiki" / "policy" / "inner.dot"
    override.write_text(template, encoding="utf-8")
    dot = er.build_dot(source, wiki, load_policy(wiki))
    assert dot == template
    assert parse_dot(dot).nodes == parse_dot(template).nodes


@pytest.mark.parametrize("form", ["command-substitution", "backticks", "heredoc"])
def test_custom_nested_forms_base_execution_and_explicit_current_error(inputs, form):
    """7db4302's raw substitution worked here; current code must not silently alter it."""
    source, wiki, _ = inputs("ordinary")
    recorder = wiki.parent / "nested_recorder.py"
    recorder.write_text(
        "import json,sys\n"
        "print(json.dumps({'args':sys.argv[1:],'stdin':sys.stdin.read()}))\n",
        encoding="utf-8",
    )
    record = shlex.join([sys.executable, str(recorder)])
    forms = {
        "command-substitution": f'{record} "$(printf %s "$source_path")"',
        "backticks": f'{record} "`printf %s "$source_path"`"',
        "heredoc": f"{record} <<'WIKI_EOF'\n$source_path\nWIKI_EOF\n",
    }
    command = forms[form]
    template = (
        "digraph custom {\nstart [shape=Mdiamond]\n"
        f'record [shape=parallelogram, tool_command="{er._dot_escape_prompt(command)}"]\n'
        "done [shape=Msquare]\nstart -> record -> done\n}\n"
    )
    # Replica of the ORIGINAL raw .replace operation, followed by the selected
    # engine parser and a real shell invoking only the synthetic recorder.
    legacy_graph = parse_dot(template.replace("$source_path", str(source)))
    validate_or_raise(legacy_graph)
    completed = subprocess.run(
        legacy_graph.nodes["record"].attrs["tool_command"],
        shell=True,
        input="",
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    expected = (
        {"args": [], "stdin": f"{source}\n"}
        if form == "heredoc"
        else {"args": [str(source)], "stdin": ""}
    )
    assert json.loads(completed.stdout) == expected
    override = wiki / ".wiki" / "policy" / "inner.dot"
    override.write_text(template, encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported nested shell"):
        er.build_dot(source, wiki, load_policy(wiki))


def test_quoted_tool_command_key_and_hash_comment_quotes_still_shell_quote(inputs):
    """Quoted DOT attribute key and '#' comments containing apostrophes stay safe."""
    source, wiki, _ = inputs("w x; touch pwned_marker #")
    marker = wiki.parent / "pwned_marker"
    recorder = wiki.parent / "qkey_recorder.py"
    recorder.write_text(
        "import json,sys\nprint(json.dumps({'args':sys.argv[1:]}))\n",
        encoding="utf-8",
    )
    override = wiki / ".wiki" / "policy" / "inner.dot"
    override.parent.mkdir(parents=True, exist_ok=True)
    record = f"{shlex.quote(sys.executable)} {shlex.quote(str(recorder))}"
    cmd_qkey = er._dot_escape_prompt(record + " $wiki_dir")
    cmd_hcmt = er._dot_escape_prompt("true # it's fine\n" + record + " $wiki_dir")
    cmd_rparen = er._dot_escape_prompt("(true)# it's fine\n" + record + " $wiki_dir")
    cmd_escaped_sep = er._dot_escape_prompt(
        "echo \\)#not_a_comment; " + record + " $wiki_dir"
    )
    cmd_line_cont = er._dot_escape_prompt(
        "true \\\n# it's a comment\n" + record + " $wiki_dir"
    )
    cmd_dollar_quote_ok = er._dot_escape_prompt(
        "echo 'foo$' >/dev/null && " + record + " $wiki_dir"
    )
    template = (
        "digraph custom {\n"
        "start [shape=Mdiamond]\n"
        f'qkey [shape=parallelogram, "tool_command"="{cmd_qkey}"]\n'
        f'ccmt [shape=parallelogram, tool_command /* note */ = /* note */ "{cmd_qkey}"]\n'
        f'bcmt [shape=parallelogram /* tool */, tool_command="{cmd_qkey}", timeout /* s */ = "900"]\n'
        f'hcmt [shape=parallelogram, tool_command="{cmd_hcmt}"]\n'
        f'rcmt [shape=parallelogram, tool_command="{cmd_rparen}"]\n'
        f'ecmt [shape=parallelogram, tool_command="{cmd_escaped_sep}"]\n'
        f'lcmt [shape=parallelogram, tool_command="{cmd_line_cont}"]\n'
        f'dqok [shape=parallelogram, tool_command="{cmd_dollar_quote_ok}"]\n'
        "done [shape=Msquare]\n"
        'start -> qkey -> ccmt -> bcmt -> hcmt -> rcmt -> ecmt -> lcmt -> dqok -> done // was: label="$source_path"\n'
        "}\n"
    )
    override.write_text(template, encoding="utf-8")

    dot = er.build_dot(source, wiki, load_policy(wiki))
    assert '// was: label="$source_path"' in dot
    graph = parse_dot(dot)
    validate_or_raise(graph)
    for node_id in ("qkey", "ccmt", "bcmt", "hcmt", "rcmt", "ecmt", "lcmt", "dqok"):
        completed = subprocess.run(
            graph.nodes[node_id].attrs["tool_command"],
            shell=True,
            cwd=str(wiki.parent),
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert json.loads(completed.stdout.splitlines()[-1])["args"] == [str(wiki)]
    assert not marker.exists()

    # Unquoted ANSI-C $'...' quoting is rejected explicitly when combined with tokens.
    ansic_cmd = er._dot_escape_prompt("echo $'a\\'b'; " + record + " $wiki_dir")
    override.write_text(
        "digraph custom {\n"
        f'a [shape=parallelogram, tool_command="{ansic_cmd}"]\n'
        "}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Unsupported ANSI-C quoting"):
        er.build_dot(source, wiki, load_policy(wiki))
