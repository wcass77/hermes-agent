"""Fork: a failed filesystem-root filename search explains its scope instead of returning a
partial listing as complete (moved from upstream's retired test_search_files_engine_selection.py)."""

import pytest

from tools.builtin.files.operations import ShellFileOperations


class RecordingEnvironment:
    is_local = False
    cwd = "/repo"

    def __init__(self, *, rg_output="/repo/one.py\n/repo/two.py\n", rg_code=0):
        self.commands = []
        self.rg_output = rg_output
        self.rg_code = rg_code

    def execute(self, command, **kwargs):
        self.commands.append(command)
        if command.startswith("test -e "):
            return {"output": "exists\n", "returncode": 0}
        if command.startswith("command -v rg"):
            return {"output": "/opt/Rip Grep/rg\n", "returncode": 0}
        if "--version" in command:
            return {"output": "ripgrep 14.1.1\n", "returncode": 0}
        if "--files" in command:
            return {"output": self.rg_output, "returncode": self.rg_code}
        return {"output": "", "returncode": 1}

    @property
    def rg_commands(self):
        return [command for command in self.commands if "--files" in command]


@pytest.mark.parametrize('roots', ['/', '//', '../..', ['/repo', '/']])
def test_failed_filesystem_root_search_explains_scope_and_rejects_partial_results(roots):
    # The root guard runs after ripgrep returns, the same way for either sort order.
    env = RecordingEnvironment(rg_output='/repo/partial.py\n', rg_code=2)
    result = ShellFileOperations(env).searcher._search_files('*.py', roots, 50, 0, 'discovery')

    assert 'filesystem-root' in result.error.lower()
    assert 'exit 2' in result.error
    assert 'narrower directory' in result.error
    assert result.files == []
    assert result.total_count == 0
    assert len(env.rg_commands) == 1


@pytest.mark.parametrize('code,output,expected_count', [
    (0, '/repo/one.py\n', 1), (1, '', 0),
    (124, '/repo/one.py\n', 1), (141, '/repo/one.py\n/repo/two.py\n', 2),
])
def test_root_search_retains_success_and_bounded_result_classification(code, output, expected_count):
    env = RecordingEnvironment(rg_output=output, rg_code=code)
    result = ShellFileOperations(env).searcher._search_files('*.py', '/', 1, 0, 'discovery')

    assert result.error is None
    assert result.total_count == expected_count
    assert result.truncated == (code in {124, 141})
    assert (result.limit_reason == 'search_timeout') == (code == 124)
