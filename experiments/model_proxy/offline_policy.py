"""只准入本地文本与本地 function tools；拒绝 Provider 托管联网能力。"""

FIELDS = {"model", "messages", "stream", "stream_options", "max_tokens", "max_completion_tokens", "n",
          "temperature", "top_p", "stop", "frequency_penalty", "presence_penalty", "tools", "tool_choice",
          "parallel_tool_calls", "seed", "store"}
# ledger_read_changes 只读容器内台账文件，不引入托管联网能力。
# Pi 会把它放进每次模型请求的 tools；不在白名单里时网关在转发前返回 400。
TOOLS = {"read", "write", "edit", "bash", "grep", "find", "ls", "ledger_read_changes"}


def validate_offline_payload(payload):
    if set(payload) - FIELDS:
        raise ValueError("unknown or hosted API extension")
    if "store" in payload and payload["store"] is not False:
        raise ValueError("provider persistence forbidden")
    if "stream_options" in payload:
        options = payload["stream_options"]
        if (not isinstance(options, dict) or set(options) - {"include_usage"}
                or ("include_usage" in options and type(options["include_usage"]) is not bool)):
            raise ValueError("unknown stream extension")
    tools = payload.get("tools", [])
    if not isinstance(tools, list):
        raise ValueError("invalid tools")
    for tool in tools:
        if not isinstance(tool, dict) or set(tool) != {"type", "function"} or tool["type"] != "function":
            raise ValueError("only local functions")
        function = tool["function"]
        if (not isinstance(function, dict) or set(function) - {"name", "description", "parameters", "strict"}
                or function.get("name") not in TOOLS):
            raise ValueError("unknown local function")
        def local_schema(value):
            if isinstance(value, dict):
                if "$ref" in value and (not isinstance(value["$ref"], str) or not value["$ref"].startswith("#/")):
                    raise ValueError("external schema reference")
                for child in value.values():
                    local_schema(child)
            elif isinstance(value, list):
                for child in value:
                    local_schema(child)
        local_schema(function.get("parameters", {}))
    choice = payload.get("tool_choice", "auto")
    if isinstance(choice, dict):
        if (set(choice) != {"type", "function"} or choice["type"] != "function"
                or not isinstance(choice["function"], dict) or set(choice["function"]) != {"name"}
                or choice["function"]["name"] not in TOOLS):
            raise ValueError("invalid tool choice")
    elif choice not in ("auto", "none", "required"):
        raise ValueError("invalid tool choice")
    for message in payload.get("messages", []):
        # reasoning_content 是实验室 DeepSeek 回传的本地思考文本。Pi 会在下一轮
        # 原样带回；它不是托管联网能力，丢掉会导致后续请求在网关被 400。
        if not isinstance(message, dict) or set(message) - {"role", "content", "tool_calls", "tool_call_id", "name", "reasoning_content"}:
            raise ValueError("invalid local message")
        content = message.get("content")
        if isinstance(content, list):
            if any(not isinstance(part, dict) or set(part) != {"type", "text"} or part["type"] != "text" for part in content):
                raise ValueError("remote or non-text input")
        elif content is not None and not isinstance(content, str):
            raise ValueError("invalid text")
