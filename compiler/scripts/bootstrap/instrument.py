"""Redirect allocation calls while preserving LLVM quoted byte strings."""
import re

# LLVM uses hexadecimal escapes for embedded quotes in byte strings.
PATTERN = re.compile(r'"[^"]*"|@(malloc|free)\(')


def instrument(ir):
    def replace(match):
        if match[1] is None:
            return match[0]
        return f"@tracked_{match[1]}("

    ir.write_text(PATTERN.sub(replace, ir.read_text()))
