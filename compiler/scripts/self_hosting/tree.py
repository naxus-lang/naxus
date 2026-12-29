"""Read Naxus arena edges, independent of Rust AST storage and node numbers."""
import struct

NAMES = {"From", "Identifier", "ArrayWord", "TypeWord", "Object", "Enum", "Match", "Throw",
         "Async", "Await", "Yield", "Of", "Unsafe", "Mut", "View", "Namespace", "Const"}


def tokens(source, lines):
    if len(lines) == 2 and lines[0] == "lex":
        return ["lex " + lines[1]]
    if not lines or len(lines) % 3:
        raise ValueError("incomplete token record")
    out = []
    last = 0
    for i in range(0, len(lines), 3):
        kind, start, end = lines[i:i+3]
        start, end = int(start), int(end)
        if not last <= start <= end <= len(source):
            raise ValueError(f"invalid token span {kind} {start} {end}")
        if kind == "Eof":
            if start != len(source) or i + 3 != len(lines):
                raise ValueError("misplaced EOF")
        elif start == end:
            raise ValueError("empty token")
        out.append(f"{kind} {start} {end}")
        last = end
    if lines[-3] != "Eof":
        raise ValueError("missing EOF")
    return out


def normalize(source, lines, *, rust_types=False):
    if lines[0] == "lex":
        return tokens(source, lines)
    boundary = lines.index("AST")
    out = tokens(source, lines[:boundary]) + ["AST"]
    data = lines[boundary+1:]
    if data[0] == "parse":
        if len(data) != 2:
            raise ValueError("invalid parse error record")
        return out + [f"parse {int(data[1])}"]
    words = [(lines[i], source[int(lines[i+1]):int(lines[i+2])])
             for i in range(0, boundary, 3)]
    tree = Tree(words, data, rust_types)
    tree.visit(len(tree.nodes) - 1)
    if len(tree.seen) != len(tree.nodes):
        raise ValueError("unreachable AST node")
    return out + tree.events


class Tree:
    def __init__(self, words, data, rust_types=False):
        self.rust_types = rust_types
        self.words = words
        self.nodes = []
        self.seen = set()
        self.events = []
        for i in range(0, len(data), 4):
            token, left, right = map(int, data[i+1:i+4])
            if not (-1 <= token < len(words)-1 and -1 <= left < len(self.nodes)
                    and -1 <= right < len(self.nodes)):
                raise ValueError(f"invalid token or child index at node {i//4}")
            self.nodes.append((data[i], token, left, right))

    def read(self, idx, expected=None):
        if idx < 0 or idx in self.seen:
            raise ValueError(f"missing or repeated child {idx}")
        self.seen.add(idx)
        item = self.nodes[idx]
        if expected is not None and item[0] != expected:
            raise ValueError(f"expected {expected}, got {item[0]}")
        return item

    def sequence(self, idx):
        items = []
        while idx != -1:
            _, _, idx, item = self.read(idx, "Sequence")
            items.append(item)
        return items[::-1]

    def visit_all(self, idx):
        items = self.sequence(idx)
        for child in items:
            self.visit(child)
        return len(items)

    def typ(self, idx, default="-"):
        if idx == -1:
            return default
        if self.nodes[idx][0] == "Length":
            _, token, _, _ = self.read(idx, "Length")
            if token < 0 or self.words[token][0] != "Integer":
                raise ValueError("invalid array length")
            return str(int(self.words[token][1]))
        _, token, args, _ = self.read(idx, "Type")
        name = self.words[token][1]
        # Rust parse_type_ref canonicalizes the type only, never i64(expr).
        if self.rust_types and name == "i64":
            name = "int"
        if args != -1:
            name += "<" + ", ".join(self.typ(arg) for arg in self.sequence(args)) + ">"
        return name

    def visit(self, idx):
        tag, token, left, right = self.read(idx)
        kind, text = self.words[token] if token >= 0 else ("", "")
        emit = self.events.append
        if tag == "File":
            self.visit_all(left)
            self.visit(right)
        elif tag == "Import":
            count = self.visit_all(left)
            emit(f"import {count} {text[1:-1].encode().hex()}")
        elif tag == "Name":
            emit(f"name {text}")
        elif tag in ("Enum", "Struct"):
            emit(f"{tag.lower()} {text}")
            self.visit_all(left)
        elif tag in ("Property", "Variant"):
            emit(f"{tag.lower()} {text} {self.typ(left)}")
        elif tag in ("Class", "Object"):
            emit(f"{tag.lower()} {text}")
            # Rust groups fields, constructor parameters and methods separately.
            members = self.sequence(left)
            for group in ({"Property"}, {"Constructor"}, {"Method", "Decorated"}):
                for member in members:
                    if self.nodes[member][0] in group:
                        self.visit(member)
        elif tag == "Decorated":
            self.visit_all(left)
            self.visit(right)
        elif tag == "Decorator":
            count = 0
            if left != -1:
                _, _, args, _ = self.read(left, "Arguments")
                count = self.visit_all(args)
            emit(f"decorator {text} {int(left != -1)} {count}")
        elif tag == "Constructor":
            for item in self.sequence(left):
                _, key, ty, _ = self.read(item, "Param")
                emit(f"ctor {self.words[key][1]} {self.typ(ty)}")
        elif tag == "ExternBlock":
            self.visit_all(left)
        elif tag == "ExternType":
            self.visit_all(left)
            emit("extern type " + text)
        elif tag == "ExternFunction":
            emit("extern function " + text)
            _, _, params, result = self.read(left, "Signature")
            self.visit_all(params)
            emit("result " + self.typ(result, "double"))
        elif tag == "Method":
            emit("method " + text)
            _, _, params, result = self.read(left, "Signature")
            self.visit_all(params)
            emit("result " + self.typ(result))
            self.visit(right)
            emit("end")
        elif tag == "Param":
            emit(f"param {text} {self.typ(left, 'double')}")
        elif tag == "Block":
            emit("block")
            self.visit_all(left)
            emit("endblock")
        elif tag == "If":
            self.visit(left)
            emit("if")
            _, _, yes, no = self.read(right, "Branches")
            self.visit(yes)
            if no != -1:
                emit("else")
                self.visit(no)
            emit("endif")
        elif tag == "For":
            _, _, init, test = self.read(left, "Header")
            _, _, cond, step = self.read(test, "TestStep")
            for label, child in (("for", init), ("cond", cond), ("step", step)):
                emit(label)
                if child != -1:
                    self.visit(child)
            self.visit(right)
        elif tag == "Match":
            self.visit(left)
            emit("match")
            self.visit_all(right)
            emit("endmatch")
        elif tag == "Arm":
            binding = "-"
            if left != -1:
                _, key, _, _ = self.read(left, "Name")
                binding = self.words[key][1]
            emit(f"arm {text} {binding}")
            self.visit(right)
        elif tag == "Let":
            if right != -1:
                self.visit(right)
            emit(f"let {text} {self.typ(left)} {int(right != -1)}")
        elif tag in ("Return", "Statement", "Throw"):
            self.visit(left)
            emit("stmt" if tag == "Statement" else tag.lower())
        elif tag == "Lambda":
            params = self.sequence(left)
            emit(f"lambda {len(params)}")
            for param in params:
                _, key, annotation, default = self.read(param, "Param")
                if annotation != -1 or default != -1:
                    raise ValueError("unsupported lambda parameter")
                emit("binding " + self.words[key][1])
            self.visit(right)
        elif tag == "NewCall":
            _, key, args, _ = self.read(left, "Type")
            parameters = ",".join(self.typ(arg) for arg in self.sequence(args))
            emit(f"call #new:{self.words[key][1]}:{parameters} {self.visit_all(right)}")
        elif tag == "New":
            ty = self.typ(left)
            count = self.visit_all(right)
            emit(f"new {ty} {count}")
        elif tag == "Initializer":
            self.visit(left)
            emit(f"init {text}")
        elif tag == "Atom":
            if kind == "Integer":
                emit(f"int {int(text, 0) if text.startswith(('0x', '0b')) else int(text)}")
            elif kind == "Number":
                emit("number " + struct.pack(">d", float(text)).hex())
            elif kind == "StringLiteral":
                emit("str " + text[1:-1].encode().hex())
            elif kind in NAMES:
                emit("id " + text)
            elif kind in ("This", "Null"):
                emit(text)
            elif kind in ("True", "False"):
                emit("bool " + text)
            else:
                raise ValueError(f"unexpected atom {kind}")
        elif tag == "Anonymous":
            emit(f"anonymous {self.visit_all(left)}")
        elif tag == "ArrayLiteral":
            emit(f"array {self.visit_all(left)}")
        elif tag == "Shift":
            self.visit(left)
            self.visit(right)
            emit("bin " + text * 2)
        elif tag in ("Binary", "Assign", "Index"):
            self.visit(left)
            self.visit(right)
            emit("bin " + text if tag == "Binary" else tag.lower())
        elif tag == "Unary":
            self.visit(left)
            # Rust folds signed literals and lowers unary operators to calls.
            last = self.events[-1]
            if text == "*":
                emit("call #deref 1")
            elif text == "-":
                if last.startswith("int "):
                    self.events[-1] = f"int {-int(last[4:])}"
                elif last.startswith("number "):
                    self.events[-1] = f"number {int(last[7:], 16) ^ (1 << 63):016x}"
                else:
                    emit("call #neg 1")
            elif text != "+":
                raise ValueError(f"unknown sign {text}")
        elif tag == "Field":
            self.visit(left)
            emit("field " + text)
        elif tag == "GenericCall":
            # Direct calls store the type and value sequences on separate edges.
            types = ", ".join(self.typ(arg) for arg in self.sequence(right))
            if not types:
                raise ValueError("missing call type arguments")
            emit(f"generic {text}<{types}> {self.visit_all(left)}")
        elif tag in ("Call", "Invoke"):
            if tag == "Invoke":
                self.visit(left)
            count = self.visit_all(right if tag == "Invoke" else left)
            emit(f"{tag.lower()} {text} {count}")
        else:
            raise ValueError(f"unknown node kind {tag}")
