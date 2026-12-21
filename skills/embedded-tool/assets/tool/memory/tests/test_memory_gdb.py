"""memory_gdb 单元测试：受限变量路径、MI 流解析、GdbController。

纯离线：伪造 MI 子进程（popenFactory），不启动真实 GDB、不连接 3333 端口、
不联网。MI transcript 均为字符串常量。
"""

import queue
import re
import sys
import time
import unittest
from pathlib import Path

TOOL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL_ROOT))

from memory_gdb import (
    GdbController,
    GdbError,
    PathSyntaxError,
    miEscape,
    miQuote,
    parseMiStream,
    parseRestrictedPath,
    pathToExpression,
)


# ---------------------------------------------------------------------------
# 离线 MI transcript 常量
# ---------------------------------------------------------------------------

MI_CONSOLE_LOAD = '~"Reading symbols from STM32H743.elf...\\n"'
MI_NOTIFY_THREAD_GROUP_ADDED = '=thread-group-added,id="i1"'
MI_NOTIFY_THREAD_GROUP_STARTED = '=thread-group-started,id="i1",pid="1234"'
MI_STATUS_DOWNLOAD = '+download,{section=".text",section-size="6668"}'
MI_EXEC_STOPPED = (
    '*stopped,reason="breakpoint-hit",disp="keep",'
    'frame={level="0",addr="0x08000100",func="main"}'
)
MI_DONE_STACK = (
    '^done,stack=[frame={level="0",addr="0x08000100",func="main"},'
    'frame={level="1",addr="0x08000200",func="Reset_Handler"}]'
)
MI_DONE_PLAIN = "^done"
MI_ERROR_ESCAPED = '^error,msg="Undefined command: \\"foo\\".",code="undefined-command"'
MI_TOKEN_RESULT = '7^done,value="42"'
MI_CONSOLE_ESCAPED = '~"a\\"b\\\\c\\td\\n"'
MI_PROMPT = "(gdb)"

MI_TRANSCRIPT_LOAD = (
    MI_NOTIFY_THREAD_GROUP_ADDED + "\n"
    + MI_CONSOLE_LOAD + "\n"
    + MI_DONE_PLAIN + "\n"
)
MI_TRANSCRIPT_MIXED = (
    MI_CONSOLE_LOAD + "\n"
    + MI_EXEC_STOPPED + "\n"
    + MI_NOTIFY_THREAD_GROUP_STARTED + "\n"
    + MI_STATUS_DOWNLOAD + "\n"
    + MI_DONE_STACK + "\n"
)


# ---------------------------------------------------------------------------
# 受限路径
# ---------------------------------------------------------------------------


class RestrictedPathTests(unittest.TestCase):
    def assertPathRejected(self, text: str) -> PathSyntaxError:
        with self.assertRaises(PathSyntaxError) as context:
            parseRestrictedPath(text)
        error = context.exception
        self.assertIsInstance(error, GdbError)
        self.assertEqual(error.code, "invalid_path")
        self.assertIn("index", error.details)
        self.assertIn("token", error.details)
        return error

    def test_identifier(self):
        info = parseRestrictedPath("scht16t")

        self.assertEqual(info["text"], "scht16t")
        self.assertEqual(info["ast"], {"kind": "identifier", "name": "scht16t"})
        self.assertFalse(info["hasDeref"])
        self.assertEqual(info["nodes"], [{"kind": "identifier", "name": "scht16t"}])

    def test_member_access(self):
        info = parseRestrictedPath("scht16t.counter")

        self.assertEqual(
            info["ast"],
            {
                "kind": "member",
                "base": {"kind": "identifier", "name": "scht16t"},
                "name": "counter",
                "arrow": False,
            },
        )
        self.assertFalse(info["hasDeref"])

    def test_arrow_member(self):
        info = parseRestrictedPath("uartRegs->cr1")

        self.assertEqual(
            info["ast"],
            {
                "kind": "member",
                "base": {"kind": "identifier", "name": "uartRegs"},
                "name": "cr1",
                "arrow": True,
            },
        )
        # arrow 是隐式解引用，但不计入 hasDeref（hasDeref 仅统计 unary *）
        self.assertFalse(info["hasDeref"])

    def test_index_member_and_arrow_combination(self):
        info = parseRestrictedPath("a.b->c[2].d")

        self.assertEqual(
            info["ast"],
            {
                "kind": "member",
                "base": {
                    "kind": "index",
                    "base": {
                        "kind": "member",
                        "base": {
                            "kind": "member",
                            "base": {"kind": "identifier", "name": "a"},
                            "name": "b",
                            "arrow": False,
                        },
                        "name": "c",
                        "arrow": True,
                    },
                    "value": 2,
                },
                "name": "d",
                "arrow": False,
            },
        )

    def test_group_and_deref(self):
        info = parseRestrictedPath("(*p).rows[0]")

        self.assertTrue(info["hasDeref"])
        self.assertEqual(
            info["ast"],
            {
                "kind": "index",
                "base": {
                    "kind": "member",
                    "base": {
                        "kind": "group",
                        "base": {
                            "kind": "deref",
                            "base": {"kind": "identifier", "name": "p"},
                        },
                    },
                    "name": "rows",
                    "arrow": False,
                },
                "value": 0,
            },
        )

    def test_preorder_nodes_and_deref_detection(self):
        info = parseRestrictedPath("*a.b")

        # C 语义：*a.b == *(a.b)，因此 deref 在 member 之上
        self.assertEqual([node["kind"] for node in info["nodes"]], ["deref", "member", "identifier"])
        self.assertTrue(info["hasDeref"])

        plain = parseRestrictedPath("a.b")
        self.assertFalse(plain["hasDeref"])
        self.assertEqual([node["kind"] for node in plain["nodes"]], ["member", "identifier"])

    def test_whitespace_is_tolerated(self):
        info = parseRestrictedPath("  * a [ 3 ] . b  ")

        self.assertTrue(info["hasDeref"])
        self.assertEqual(pathToExpression(info), "*a[3].b")

    def test_rejects_function_call(self):
        error = self.assertPathRejected("readRegister(x)")

        self.assertIn("函数调用", error.message)

    def test_rejects_assignment(self):
        self.assertIn("赋值", self.assertPathRejected("scht16t = 1").message)
        self.assertIn("赋值", self.assertPathRejected("a.b += 2").message)

    def test_rejects_increment(self):
        self.assertIn("递增", self.assertPathRejected("counter++").message)
        self.assertIn("递增", self.assertPathRejected("--counter").message)

    def test_rejects_comma_expression(self):
        self.assertIn("逗号", self.assertPathRejected("a, b").message)

    def test_rejects_cast(self):
        self.assertIn("cast", self.assertPathRejected("(int)value").message)

    def test_rejects_arithmetic(self):
        self.assertIn("运算符", self.assertPathRejected("a + b").message)
        self.assertIn("运算符", self.assertPathRejected("a * b").message)
        self.assertIn("运算符", self.assertPathRejected("a == b").message)

    def test_rejects_string_literal(self):
        error = self.assertPathRejected('"text"')

        self.assertEqual(error.details["token"], '"')

    def test_rejects_float_index(self):
        error = self.assertPathRejected("a[1.5]")

        self.assertEqual(error.details["token"], ".")

    def test_rejects_negative_index(self):
        error = self.assertPathRejected("a[-1]")

        self.assertIn("负下标", error.message)
        self.assertEqual(error.details["token"], "-")

    def test_rejects_unknown_token(self):
        self.assertEqual(self.assertPathRejected("a$b").details["token"], "$")
        self.assertEqual(self.assertPathRejected("a@b").details["token"], "@")

    def test_rejects_empty_path(self):
        error = self.assertPathRejected("   ")

        self.assertIn("路径为空", error.message)

    def test_rejects_trailing_identifier(self):
        self.assertIn("多余标识符", self.assertPathRejected("a b").message)

    def test_rejects_address_of_operator(self):
        error = self.assertPathRejected("&a")

        self.assertEqual(error.details["token"], "&")

    def test_rejects_non_string_input(self):
        with self.assertRaises(PathSyntaxError) as context:
            parseRestrictedPath(123)  # type: ignore[arg-type]
        self.assertEqual(context.exception.code, "invalid_path")

    def test_path_to_expression_roundtrip(self):
        for text in ("x", "a.b.c", "p->next", "arr[12]", "(*p).f[0]", "*p->rows[3].value"):
            info = parseRestrictedPath(text)
            rendered = pathToExpression(info)
            self.assertEqual(parseRestrictedPath(rendered)["ast"], info["ast"], text)

    def test_path_to_expression_accepts_raw_string(self):
        self.assertEqual(pathToExpression("a[0].b"), "a[0].b")

    def test_path_to_expression_rejects_forged_ast(self):
        with self.assertRaises(PathSyntaxError):
            pathToExpression({"ast": {"kind": "eval", "code": "system(1)"}})
        with self.assertRaises(PathSyntaxError):
            pathToExpression({"ast": {"kind": "identifier", "name": "a; rm -rf"}})
        with self.assertRaises(PathSyntaxError):
            pathToExpression(
                {
                    "ast": {
                        "kind": "index",
                        "base": {"kind": "identifier", "name": "a"},
                        "value": -1,
                    }
                }
            )
        with self.assertRaises(PathSyntaxError):
            pathToExpression({"text": "a"})


# ---------------------------------------------------------------------------
# MI 流解析
# ---------------------------------------------------------------------------


class MiStreamTests(unittest.TestCase):
    def test_done_with_nested_tuple_list(self):
        entries = parseMiStream(MI_DONE_STACK + "\n")

        self.assertEqual(len(entries), 1)
        done = entries[0]
        self.assertEqual(done["type"], "done")
        frames = done["payload"]["stack"]
        self.assertEqual([frame["func"] for frame in frames], ["main", "Reset_Handler"])
        self.assertEqual(frames[0]["addr"], "0x08000100")

    def test_error_with_c_escapes(self):
        entries = parseMiStream(MI_ERROR_ESCAPED + "\n")

        self.assertEqual(entries[0]["type"], "error")
        self.assertEqual(entries[0]["payload"]["msg"], 'Undefined command: "foo".')
        self.assertEqual(entries[0]["payload"]["code"], "undefined-command")

    def test_async_record_types(self):
        entries = parseMiStream(MI_TRANSCRIPT_MIXED)

        self.assertEqual(
            [entry["type"] for entry in entries],
            ["console", "exec", "notify", "status", "done"],
        )
        self.assertEqual(entries[1]["payload"]["reason"], "breakpoint-hit")
        self.assertEqual(entries[2]["payload"]["pid"], "1234")
        self.assertEqual(entries[3]["message"], "download")
        self.assertEqual(entries[3]["payload"]["section"], ".text")

    def test_result_record_collects_previous_records(self):
        entries = parseMiStream(MI_TRANSCRIPT_LOAD)

        done = entries[-1]
        self.assertEqual(done["type"], "done")
        self.assertEqual([record["type"] for record in done["records"]], ["notify", "console"])
        self.assertEqual(entries[0]["records"], [])

    def test_token_is_preserved(self):
        entries = parseMiStream(MI_TOKEN_RESULT + "\n")

        self.assertEqual(entries[0]["token"], 7)
        self.assertEqual(entries[0]["payload"]["value"], "42")

    def test_console_escapes_are_decoded(self):
        entries = parseMiStream(MI_CONSOLE_ESCAPED + "\n")

        self.assertEqual(entries[0]["type"], "console")
        self.assertEqual(entries[0]["payload"], 'a"b\\c\td\n')

    def test_fragmented_record_across_chunks(self):
        entries = parseMiStream(["4^done,register-", 'names=["r0","sp"]\n'])

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["token"], 4)
        self.assertEqual(entries[0]["payload"]["register-names"], ["r0", "sp"])

    def test_eof_tail_without_newline(self):
        entries = parseMiStream(['*stopped,reason="signal-received"'])

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["type"], "exec")

    def test_prompt_line_is_not_a_result(self):
        entries = parseMiStream(MI_PROMPT + "\n")

        self.assertEqual(entries[0]["type"], "prompt")

    def test_blank_lines_are_skipped(self):
        self.assertEqual(parseMiStream("\n\n   \n"), [])

    def test_string_input_is_accepted(self):
        entries = parseMiStream(MI_TRANSCRIPT_LOAD + MI_DONE_PLAIN)

        self.assertEqual(len(entries), 4)


# ---------------------------------------------------------------------------
# MI 参数编码
# ---------------------------------------------------------------------------


class MiQuoteTests(unittest.TestCase):
    def test_quote_simple_text(self):
        self.assertEqual(miQuote("scht16t"), '"scht16t"')

    def test_escape_special_characters(self):
        self.assertEqual(miEscape('a"b\\c\nd'), 'a\\"b\\\\c\\nd')

    def test_escape_control_characters_as_octal(self):
        self.assertEqual(miEscape("\x01"), "\\001")
        self.assertEqual(miQuote("\x01"), '"\\001"')

    def test_quote_coerces_non_string(self):
        self.assertEqual(miQuote(123), '"123"')

    def test_quote_roundtrip_through_mi_parser(self):
        sample = 'a"b\\c\n\tx\x01'
        entries = parseMiStream("^done,value=" + miQuote(sample))

        self.assertEqual(entries[0]["payload"]["value"], sample)


# ---------------------------------------------------------------------------
# 伪造的 GDB MI 子进程
# ---------------------------------------------------------------------------


class FakeStdin:
    """伪造 stdin：把写入文本按行回调给 handler。"""

    def __init__(self, onWrite):
        self._onWrite = onWrite
        self.closed = False

    def write(self, data):
        if self.closed:
            raise ValueError("stdin closed")
        self._onWrite(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class FakePipeSource:
    """伪造 stdout/stderr 读取端：readline 阻塞直到收到数据或关闭。"""

    def __init__(self, initialLines=None):
        self._queue = queue.Queue()
        self._closed = False
        for line in initialLines or []:
            self.push(line)

    def push(self, line):
        self._queue.put(line)

    def close(self):
        if not self._closed:
            self._closed = True
            self._queue.put(None)

    def readline(self):
        item = self._queue.get()
        if item is None:
            return ""
        return item


class FakeMiProcess:
    """伪造 GDB 子进程：每条 MI 命令由 handler 脚本化为若干响应行。"""

    def __init__(self, argv, handler, initialStdout=None, initialStderr=None, **kwargs):
        self.argv = list(argv)
        self.spawnKwargs = dict(kwargs)
        self.commandLines = []
        self.stdin = FakeStdin(self._handleInput)
        self.stdout = FakePipeSource(initialStdout)
        self.stderr = FakePipeSource(initialStderr)
        self.returncode = None
        self._handler = handler
        self._buffer = ""

    def _handleInput(self, data):
        self._buffer += data
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self.commandLines.append(line)
            match = re.match(r"^(\d+)", line)
            token = match.group(1) if match else ""
            for response in self._handler(line):
                # 真实 GDB 只在结果记录上回显命令 token。
                if response.startswith("^"):
                    response = token + response
                self.stdout.push(response + "\n")

    def terminate(self):
        if self.returncode is None:
            self.returncode = 15
        self.stdout.close()
        self.stderr.close()

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def poll(self):
        return self.returncode


FULL_REGISTER_NAMES = (
    ["r%d" % index for index in range(13)]
    + ["sp", "lr", "pc", "xpsr", "msp", "psp", "s0", "s1"]
)

EXPECTED_SAFETY_SETTINGS = (
    "-gdb-set auto-load off",
    "-gdb-set auto-load-scripts off",
    "-gdb-set print pretty off",
    "-gdb-set print elements 0",
    "-gdb-set may-call-functions off",
    "-gdb-set may-write-registers off",
    "-gdb-set may-write-memory off",
    "-gdb-set confirm off",
    "-gdb-set pagination off",
    "-gdb-set non-stop off",
)

FAKE_EXECUTABLE = "C:/fake-tools/arm-none-eabi-gdb.exe"
FAKE_ELF = "D:/workspace/build/Debug/STM32H743.elf"


def buildRegisterRecords(names):
    """由寄存器名列表构造 -data-list-register-names 与 values 的 payload 文本。"""
    namesJson = "[" + ",".join('"{}"'.format(name) for name in names) + "]"
    valuesJson = "[" + ",".join(
        '{{number="{}",value="0x{:08x}"}}'.format(number, 0x1000 + number)
        for number in range(len(names))
    ) + "]"
    return namesJson, valuesJson


def makeMiHandler(overrides=None, registerNames=None):
    """构造按裸 MI 命令返回响应行的 handler。"""
    scripted = {command: list(lines) for command, lines in (overrides or {}).items()}
    namesJson, valuesJson = buildRegisterRecords(registerNames or FULL_REGISTER_NAMES)

    def handler(line):
        bare = line.split(" ", 1)[0].lstrip("0123456789")
        if bare in scripted:
            return list(scripted[bare])
        if bare == "-gdb-set":
            return ["^done"]
        if bare == "-file-exec-and-symbols":
            return ["^done"]
        if bare == "-gdb-exit":
            return ["^exit"]
        if bare == "-stack-select-frame":
            return ["^done"]
        if bare == "-var-create":
            return ['^done,name="_mr_var",numchild="0",value="42",type="unsigned int"']
        if bare == "-var-delete":
            return ['^done,ndeleted="1"']
        if bare == "-data-evaluate-expression":
            return ['^done,value="0x24019ac0 <scht16t>"']
        if bare == "-data-list-register-names":
            return ["^done,register-names=" + namesJson]
        if bare == "-data-list-register-values":
            return ["^done,register-values=" + valuesJson]
        return ['^error,msg="unknown command: {}"'.format(bare)]

    return handler


class GdbControllerTests(unittest.TestCase):
    ELF_PATH = FAKE_ELF

    def makeController(self, handler=None, initialStdout=None, initialStderr=None,
                       timeoutMs=1000, elfPath=None):
        box = {}
        handler = handler or makeMiHandler()

        def factory(argv, **kwargs):
            process = FakeMiProcess(
                argv, handler, initialStdout=initialStdout,
                initialStderr=initialStderr, **kwargs,
            )
            box["process"] = process
            return process

        controller = GdbController(
            FAKE_EXECUTABLE,
            elfPath or self.ELF_PATH,
            timeoutMs=timeoutMs,
            popenFactory=factory,
        )
        return controller, box

    def startedController(self, **kwargs):
        controller, box = self.makeController(**kwargs)
        controller.start()
        self.addCleanup(controller.stop)
        return controller, box["process"], box

    @staticmethod
    def bareCommands(process):
        return [line.lstrip("0123456789") for line in process.commandLines]

    def waitFor(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    # -- 启动 --------------------------------------------------------------

    def test_start_builds_required_argv_and_text_pipes(self):
        controller, box = self.makeController()

        controller.start()
        process = box["process"]

        self.assertEqual(process.argv[0], FAKE_EXECUTABLE)
        self.assertIn("--nx", process.argv)
        self.assertIn("--nh", process.argv)
        self.assertIn("--interpreter=mi2", process.argv)
        self.assertTrue(process.spawnKwargs.get("text"))
        self.assertEqual(process.spawnKwargs.get("encoding"), "utf-8")

    def test_safety_settings_are_sent_before_loading_elf(self):
        controller, process, _box = self.startedController()

        commands = self.bareCommands(process)
        elfCommand = "-file-exec-and-symbols " + miQuote(self.ELF_PATH)
        self.assertIn(elfCommand, commands)
        elfIndex = commands.index(elfCommand)
        for setting in EXPECTED_SAFETY_SETTINGS:
            self.assertIn(setting, commands)
            self.assertLess(commands.index(setting), elfIndex)

    def test_unsupported_setting_is_recorded_without_raising(self):
        fallback = makeMiHandler()

        def handler(line):
            if "auto-load-scripts" in line:
                return ['^error,msg="No symbol table is loaded."']
            return fallback(line)

        controller, process, _box = self.startedController(handler=handler)

        self.assertEqual(
            controller.unsupportedSettings,
            [
                {
                    "command": "-gdb-set auto-load-scripts off",
                    "code": None,
                    "message": "No symbol table is loaded.",
                }
            ],
        )
        # 不支持的设置不阻止后续加载 ELF。
        commands = self.bareCommands(process)
        self.assertIn("-file-exec-and-symbols " + miQuote(self.ELF_PATH), commands)

    def test_elf_path_uses_mi_encoding(self):
        elfPath = "D:\\build\\Debug\\STM32\"H743.elf"
        controller, process, _box = self.startedController(elfPath=elfPath)

        expected = "-file-exec-and-symbols " + miQuote(elfPath)
        self.assertIn(expected, self.bareCommands(process))
        self.assertIn("\\\\", expected)
        self.assertIn('\\"', expected)

    def test_elf_load_error_raises(self):
        handler = makeMiHandler({"-file-exec-and-symbols": ['^error,msg="No such file"']})
        controller, _box = self.makeController(handler=handler)

        with self.assertRaises(GdbError) as context:
            controller.start()

        self.assertEqual(context.exception.code, "gdb_elf_load_failed")
        self.assertIn("-file-exec-and-symbols", context.exception.details["miCommand"])
        self.assertEqual(context.exception.details["miMessage"], "No such file")
        controller.stop()

    # -- 命令通道 ----------------------------------------------------------

    def test_command_prefixes_incrementing_token(self):
        controller, process, _box = self.startedController()
        countBefore = len(process.commandLines)

        result = controller.command("-data-list-register-names")

        expectedToken = countBefore + 1
        self.assertEqual(result["token"], expectedToken)
        self.assertEqual(result["type"], "done")
        self.assertEqual(
            process.commandLines[-1],
            "{}-data-list-register-names".format(expectedToken),
        )

    def test_command_collects_async_and_stream_records(self):
        handler = makeMiHandler(
            {
                "-data-list-register-values": [
                    MI_EXEC_STOPPED,
                    MI_NOTIFY_THREAD_GROUP_STARTED,
                    '~"note\\n"',
                    "^done,register-values=[]",
                ]
            }
        )
        controller, _process, _box = self.startedController(handler=handler)

        result = controller.command("-data-list-register-values x")

        self.assertEqual(result["type"], "done")
        self.assertEqual(
            [record["type"] for record in result["records"]],
            ["exec", "notify", "console"],
        )
        self.assertEqual(result["payload"], {"register-values": []})

    def test_command_returns_error_result_without_raising(self):
        handler = makeMiHandler(
            {"-var-create": ['^error,msg="No symbol table is loaded.",code="no-symbol-table"']}
        )
        controller, _process, _box = self.startedController(handler=handler)

        result = controller.command('-var-create x * "scht16t"')

        self.assertEqual(result["type"], "error")
        self.assertEqual(result["payload"]["msg"], "No symbol table is loaded.")
        self.assertEqual(result["payload"]["code"], "no-symbol-table")

    def test_command_rejects_non_mi_command(self):
        controller, _process, _box = self.startedController()

        with self.assertRaises(GdbError) as context:
            controller.command("gdb-version")

        self.assertEqual(context.exception.code, "gdb_invalid_command")

    def test_command_timeout_raises_gdb_timeout(self):
        handler = makeMiHandler({"-data-list-register-names": []})
        controller, process, _box = self.startedController(handler=handler, timeoutMs=500)

        started = time.monotonic()
        with self.assertRaises(GdbError) as context:
            controller.command("-data-list-register-names", timeoutMs=80)
        elapsed = time.monotonic() - started

        self.assertEqual(context.exception.code, "gdb_timeout")
        self.assertEqual(context.exception.details["command"], "-data-list-register-names")
        self.assertEqual(context.exception.details["timeoutMs"], 80)
        self.assertGreaterEqual(elapsed, 0.05)
        self.assertLess(elapsed, 5.0)
        self.assertIn("-data-list-register-names", self.bareCommands(process)[-1])

    def test_timeout_details_carry_stderr_tail(self):
        handler = makeMiHandler({"-data-list-register-names": []})
        controller, process, _box = self.startedController(
            handler=handler,
            initialStderr=["warning: remote target not responding\n"],
            timeoutMs=500,
        )
        self.assertTrue(self.waitFor(lambda: len(controller._stderrLines) > 0))

        with self.assertRaises(GdbError) as context:
            controller.command("-data-list-register-names", timeoutMs=80)

        self.assertEqual(context.exception.code, "gdb_timeout")
        self.assertIn("warning: remote target not responding", context.exception.details["stderr"])

    def test_command_after_eof_raises_gdb_eof(self):
        controller, process, _box = self.startedController()

        process.stdout.close()

        with self.assertRaises(GdbError) as context:
            controller.command("-data-list-register-names", timeoutMs=500)

        self.assertEqual(context.exception.code, "gdb_eof")

    def test_command_before_start_raises(self):
        controller, _box = self.makeController()

        with self.assertRaises(GdbError) as context:
            controller.command("-data-list-register-names")
        self.assertEqual(context.exception.code, "gdb_not_started")

        with self.assertRaises(GdbError) as context:
            controller.loadElf()
        self.assertEqual(context.exception.code, "gdb_not_started")

        with self.assertRaises(GdbError) as context:
            controller.cpuRegisters()
        self.assertEqual(context.exception.code, "gdb_not_started")

    def test_stop_sends_exit_and_terminates(self):
        controller, box = self.makeController()
        controller.start()
        process = box["process"]

        controller.stop()

        self.assertIn("-gdb-exit", self.bareCommands(process))
        self.assertIsNone(controller.process)
        self.assertEqual(process.returncode, 15)
        controller.stop()  # 幂等

    # -- 帧选择 ------------------------------------------------------------

    def test_select_frame_sends_level(self):
        controller, process, _box = self.startedController()

        controller.selectFrame(2)
        controller.selectFrame({"level": "1"})

        commands = self.bareCommands(process)
        self.assertIn("-stack-select-frame 2", commands)
        self.assertIn("-stack-select-frame 1", commands)

    def test_select_frame_rejects_invalid_level(self):
        controller, _process, _box = self.startedController()

        for frame in (-1, "top", None, True, 1.5):
            with self.assertRaises(GdbError) as context:
                controller.selectFrame(frame)
            self.assertEqual(context.exception.code, "gdb_invalid_frame")

    # -- 受限路径查询 ------------------------------------------------------

    def test_query_type_returns_metadata_and_deletes_varobj(self):
        handler = makeMiHandler(
            {"-var-create": ['^done,name="mrVar1",numchild="18",value="{...}",type="SCHStruc"']}
        )
        controller, process, _box = self.startedController(handler=handler)

        result = controller.queryType("scht16t")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["expression"], "scht16t")
        self.assertEqual(result["type"], "SCHStruc")
        self.assertEqual(result["numchild"], 18)
        self.assertEqual(result["value"], "{...}")
        commands = self.bareCommands(process)
        self.assertIn('-var-create mrVar1 * "scht16t"', commands)
        self.assertIn("-var-delete mrVar1", commands)

    def test_query_type_error_raises_gdb_error(self):
        handler = makeMiHandler({"-var-create": ['^error,msg="No symbol table is loaded."']})
        controller, _process, _box = self.startedController(handler=handler)

        with self.assertRaises(GdbError) as context:
            controller.queryType("scht16t.counter")

        self.assertEqual(context.exception.code, "gdb_query_failed")
        self.assertEqual(context.exception.details["miMessage"], "No symbol table is loaded.")

    def test_query_address_parses_hex_and_symbol(self):
        controller, process, _box = self.startedController()

        result = controller.queryAddress("scht16t")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["address"], "0x24019ac0")
        self.assertEqual(result["storage"], "address")
        self.assertEqual(result["symbol"], "scht16t")
        self.assertIn('-data-evaluate-expression "&(scht16t)"', self.bareCommands(process))

    def test_query_address_optimized_out_storage(self):
        handler = makeMiHandler(
            {"-data-evaluate-expression": ['^error,msg="value has been optimized out"']}
        )
        controller, _process, _box = self.startedController(handler=handler)

        result = controller.queryAddress("scht16t")

        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["address"])
        self.assertEqual(result["storage"], "optimized_out")

    def test_query_address_register_storage(self):
        handler = makeMiHandler(
            {
                "-data-evaluate-expression": [
                    '^error,msg="Attempt to take address of value not located in memory."'
                ]
            }
        )
        controller, _process, _box = self.startedController(handler=handler)

        result = controller.queryAddress("scht16t")

        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["address"])
        self.assertEqual(result["storage"], "register")

    def test_query_sizeof_parses_value(self):
        handler = makeMiHandler({"-data-evaluate-expression": ['^done,value="120"']})
        controller, process, _box = self.startedController(handler=handler)

        result = controller.querySizeof("scht16t")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["sizeof"], 120)
        self.assertIn(
            '-data-evaluate-expression "sizeof(scht16t)"',
            self.bareCommands(process),
        )

    def test_query_location_combines_address_and_type(self):
        handler = makeMiHandler(
            {"-var-create": ['^done,name="mrVar1",numchild="2",value="{...}",type="SCHStruc"']}
        )
        controller, _process, _box = self.startedController(handler=handler)

        result = controller.queryLocation("scht16t")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["storage"], "address")
        self.assertEqual(result["address"], "0x24019ac0")
        self.assertEqual(result["type"], "SCHStruc")
        self.assertEqual(result["numchild"], 2)

    def test_deref_and_arrow_paths_are_not_evaluated(self):
        controller, process, _box = self.startedController()
        unsafePaths = (
            "*p",
            "(*p).field",
            "p->field",
            "a->rows[0].value",
            parseRestrictedPath("*p"),
            parseRestrictedPath("p->rows[1]"),
        )

        for path in unsafePaths:
            for method in (
                controller.queryType,
                controller.queryAddress,
                controller.querySizeof,
                controller.queryLocation,
            ):
                commandsBefore = list(process.commandLines)
                result = method(path)
                self.assertEqual(result["status"], "unsupported", (path, method.__name__))
                self.assertIn("reason", result)
                self.assertEqual(process.commandLines, commandsBefore, (path, method.__name__))

    def test_path_queries_reject_forged_ast(self):
        controller, _process, _box = self.startedController()
        forged = {"ast": {"kind": "eval", "code": "system(1)"}}

        for method in (
            controller.queryType,
            controller.queryAddress,
            controller.querySizeof,
            controller.queryLocation,
        ):
            with self.assertRaises(PathSyntaxError):
                method(forged)

    def test_path_queries_reject_unrestricted_strings(self):
        controller, _process, _box = self.startedController()

        with self.assertRaises(PathSyntaxError):
            controller.queryAddress("system(1)")
        with self.assertRaises(PathSyntaxError):
            controller.queryType("a = 1")

    # -- 寄存器 ------------------------------------------------------------

    def test_register_names(self):
        controller, _process, _box = self.startedController(
            handler=makeMiHandler(registerNames=["r0", "r1", "sp", "pc"])
        )

        names = controller.registerNames()

        self.assertEqual(
            names,
            [
                {"name": "r0", "number": 0},
                {"name": "r1", "number": 1},
                {"name": "sp", "number": 2},
                {"name": "pc", "number": 3},
            ],
        )

    def test_cpu_registers_full(self):
        controller, _process, _box = self.startedController()

        result = controller.cpuRegisters()

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["core"]["pc"], "0x0000100f")
        self.assertEqual(result["core"]["sp"], "0x0000100d")
        self.assertEqual(result["core"]["lr"], "0x0000100e")
        self.assertEqual(result["core"]["xpsr"], "0x00001010")
        self.assertEqual(result["core"]["r0"], "0x00001000")
        self.assertEqual(result["core"]["msp"], "0x00001011")
        self.assertEqual(result["core"]["psp"], "0x00001012")
        self.assertIn("s0", result["float"])
        self.assertTrue(all(item["status"] == "ok" for item in result["registers"]))

    def test_cpu_registers_partial_marks_missing(self):
        handler = makeMiHandler(registerNames=["r0", "r1", "sp", "lr", "pc", "cpsr", "msp"])
        controller, _process, _box = self.startedController(handler=handler)

        result = controller.cpuRegisters()

        self.assertEqual(result["status"], "partial")
        self.assertIn("psp", result["missing"])
        self.assertIn("r2", result["missing"])
        self.assertIn("xpsr", result["core"])
        unsupported = [
            item for item in result["registers"]
            if item["name"] == "psp" and item["status"] == "unsupported"
        ]
        self.assertEqual(len(unsupported), 1)
        self.assertIsNone(unsupported[0]["number"])
        self.assertIsNone(unsupported[0]["value"])

    def test_cpu_registers_error_result(self):
        handler = makeMiHandler({"-data-list-register-values": ['^error,msg="No registers."']})
        controller, _process, _box = self.startedController(handler=handler)

        result = controller.cpuRegisters()

        self.assertEqual(result["status"], "error")
        self.assertEqual(result["message"], "No registers.")
        self.assertEqual(result["registers"], [])
        self.assertIn("pc", result["missing"])
        self.assertIn("psp", result["missing"])


if __name__ == "__main__":
    unittest.main()
