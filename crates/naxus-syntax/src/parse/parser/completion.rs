use super::*;

impl Parser {
    /// Only synchronous bindings in still-open blocks offer allocation methods.
    pub fn memory_completion(prefix: &str) -> Option<&'static [&'static str]> {
        let p = Self::new(prefix).ok()?;
        let tokens = &p.tokens;
        let end = tokens.len().checked_sub(1)?;
        if tokens[end].token != Token::Dot {
            return None;
        }
        let Token::Ident(receiver) = &tokens.get(end.checked_sub(1)?)?.token else {
            return None;
        };
        match receiver.as_str() {
            "Http" => {
                return Some(&[
                    "serve",
                    "ok",
                    "created",
                    "json",
                    "noContent",
                    "badRequest",
                    "notFound",
                ]);
            }
            "Sse" => return Some(&["event"]),
            "Task" => {
                return Some(&[
                    "all",
                    "spawn",
                    "run",
                    "yield",
                    "sleep",
                    "race",
                    "allSettled",
                    "readTextAsync",
                    "writeTextAsync",
                    "readLinesAsync",
                    "readSocketAsync",
                    "writeSocketAsync",
                    "listenAsync",
                    "connectAsync",
                    "acceptAsync",
                    "connectTlsAsync",
                    "readBytesAsync",
                    "writeBytesAsync",
                    "acceptTlsAsync",
                    "socketPort",
                    "closeSocket",
                ]);
            }
            "Overflow" => return Some(&["DropOldest", "DropNewest", "Latest", "Wait", "Error"]),
            "Subject" => return Some(&["fixed"]),
            "Observable" => return Some(&["merge", "combineLatest"]),
            "Thread" => return Some(&["scope"]),
            "MemoryOrder" => return Some(&["Relaxed", "Acquire", "Release", "AcqRel", "SeqCst"]),
            "Parallel" => return Some(&["invoke", "forEach", "map", "filter", "sum", "count"]),
            _ => {}
        }
        for types in tokens[..end].windows(3).rev() {
            if matches!(&types[0].token,Token::Ident(name) if name==receiver)
                && types[1].token == Token::Colon
                && let Token::Ident(ty) = &types[2].token
            {
                match ty.as_str() {
                    "HttpOptions" => return Some(&["bind", "limits"]),
                    "HttpsOptions" => return Some(&["tls"]),
                    "WebSocketBinary" => return Some(&["bytes"]),
                    "HttpServer" => return Some(&["listen"]),
                    "WebSocketConnection" => {
                        return Some(&["messages", "send", "binaryMessages", "sendBytes"]);
                    }
                    "HttpRequest" => {
                        return Some(&["method", "path", "query", "headers", "body", "signal"]);
                    }
                    _ => break,
                }
            }
        }
        let mut depth = 0;
        for i in (0..end).rev() {
            match tokens[i].token {
                Token::RBrace => depth += 1,
                Token::LBrace if depth > 0 => depth -= 1,
                Token::Let if depth == 0 => {
                    if let [_, n, _, tail @ ..] = &tokens[i..end]
                        && matches!(&n.token,Token::Ident(n) if n==receiver)
                    {
                        let mut names = tail
                            .iter()
                            .take_while(|t| t.token != Token::Semi)
                            .filter_map(|t| {
                                if let Token::Ident(name) = &t.token {
                                    Some(name.as_str())
                                } else {
                                    None
                                }
                            });
                        let first = names.next();
                        if first == Some("Subscription")
                            || names
                                .clone()
                                .any(|n| matches!(n, "subscribe" | "subscribeAsync"))
                        {
                            return Some(&["unsubscribe", "unsubscribeAsync", "join"]);
                        }
                        if first == Some("Observable") || names.clone().any(|n| n == "asObservable")
                        {
                            return Some(&[
                                "subscribe",
                                "subscribeAsync",
                                "filter",
                                "map",
                                "take",
                                "distinctUntilChanged",
                                "concatMap",
                                "mergeMap",
                                "switchMap",
                                "debounce",
                                "throttle",
                                "toAsyncStream",
                            ]);
                        }
                        if first == Some("Subject") {
                            return Some(&[
                                "asObservable",
                                "subscribe",
                                "subscribeAsync",
                                "next",
                                "nextAsync",
                                "nextFrom",
                                "error",
                                "complete",
                                "map",
                                "filter",
                                "take",
                                "distinctUntilChanged",
                                "concatMap",
                                "mergeMap",
                                "switchMap",
                                "debounce",
                                "throttle",
                                "toAsyncStream",
                            ]);
                        }
                    }
                    if let [_, n, _, new, kind, ..] = &tokens[i..end]
                        && matches!(&n.token,Token::Ident(n) if n==receiver)
                        && new.token == Token::New
                        && let Token::Ident(kind) = &kind.token
                    {
                        match kind.as_str() {
                            "Atomic" => {
                                return Some(&[
                                    "load",
                                    "store",
                                    "exchange",
                                    "compareExchange",
                                    "fetchAdd",
                                    "fetchSub",
                                    "fetchAnd",
                                    "fetchOr",
                                    "fetchXor",
                                ]);
                            }
                            "Channel" => return Some(&["send", "receive", "close"]),
                            "Mutex" => return Some(&["withLock"]),
                            "ThreadPool" => {
                                return Some(&[
                                    "invoke", "forEach", "map", "filter", "sum", "count",
                                ]);
                            }
                            _ => break,
                        }
                    }
                }
                _ => {}
            }
        }
        if receiver == "Fields" {
            return Some(&["count", "name", "kind", "map"]);
        }
        if receiver == "Field" {
            return Some(&["index", "name", "kind", "nullable", "value"]);
        }
        if receiver == "Arena" || receiver == "Pool" {
            return Some(&["with"]);
        }
        let mut frames = vec![];
        for (i, t) in tokens.iter().enumerate() {
            match &t.token {
                Token::RBrace => {
                    frames.pop();
                }
                Token::LBrace => {
                    let mut frame = None;
                    if i >= 6
                        && matches!(&tokens[i-1].token,Token::Op(op) if op=="=>")
                        && matches!(&tokens[i-2].token,Token::Ident(n) if n==receiver)
                    {
                        let start = tokens[..i]
                            .iter()
                            .rposition(|t| {
                                matches!(t.token, Token::LBrace | Token::RBrace | Token::Semi)
                            })
                            .map_or(0, |n| n + 1);
                        if let [a, b, c, ..] = &tokens[start..i]
                            && b.token == Token::Dot
                            && matches!(&c.token,Token::Ident(n) if n=="with"||n=="withFrame"||n=="scope")
                            && let Token::Ident(kind) = &a.token
                        {
                            frame = Some(if matches!(&c.token,Token::Ident(n) if n=="withFrame") {
                                "Arena"
                            } else {
                                kind.as_str()
                            });
                        }
                    }
                    frames.push(frame);
                }
                _ => {}
            }
        }
        match frames.into_iter().rev().flatten().next()? {
            "Thread" => Some(&["spawn", "spawnMut", "spawnOwned"]),
            "Arena" => Some(&["list", "map", "object", "withFrame"]),
            "Pool" => Some(&["insert", "get", "has", "remove"]),
            _ => None,
        }
    }

    /// Resolve a typed reference parameter/local, or a loan of a named typed
    /// variable. Only inspect declarations visible at the unfinished dot.
    pub fn reference_completion(prefix: &str) -> Option<TypeRef> {
        let mut p = Self::new(prefix).ok()?;
        let end = p.tokens.iter().rposition(|t| t.token == Token::Dot)?;
        if !matches!(
            p.tokens.get(end + 1).map(|t| &t.token),
            Some(Token::Ident(_)) | None
        ) || p.tokens.len() > end + 2
        {
            return None;
        }
        let Token::Ident(receiver) = p.tokens.get(end.checked_sub(1)?)?.token.clone() else {
            return None;
        };
        let mut types = HashMap::new();
        let mut scopes = Vec::new();
        for i in 0..end {
            p.pos = i;
            match p.token_at(0)? {
                Token::LBrace => scopes.push(types.clone()),
                Token::RBrace => {
                    types = scopes.pop().unwrap_or_default();
                    if scopes.len() <= 1 {
                        types.clear()
                    }
                }
                Token::Ident(name) if p.token_at(1) == Some(&Token::Colon) => {
                    let name = name.clone();
                    p.pos += 2;
                    if let Ok(tr) = p.parse_type_ref(false) {
                        types.insert(name, tr);
                    }
                }
                Token::Let => {
                    if let Ok(Stmt::Let {
                        name,
                        init: Some(init),
                        ..
                    }) = p.parse_let_stmt()
                    {
                        match init {
                            Expr::New {
                                type_name,
                                type_args,
                                ..
                            } => {
                                types.insert(
                                    name,
                                    TypeRef {
                                        name: type_name,
                                        type_args,
                                    },
                                );
                            }
                            Expr::Call { callee, args }
                                if matches!(callee.as_str(), "#ref" | "#mut") =>
                            {
                                let item = match &args[0] {
                                    Expr::Variable { name, .. } => {
                                        types.get(name).map(format_type_ref)
                                    }
                                    Expr::Index { object, .. } => crate::ast::root_name(object)
                                        .and_then(|n| types.get(n))
                                        .and_then(|t| t.type_args.first().cloned()),
                                    _ => None,
                                };
                                if let Some(item) = item {
                                    types.insert(
                                        name,
                                        TypeRef {
                                            name: "Ref".into(),
                                            type_args: vec![item],
                                        },
                                    );
                                }
                            }
                            _ => {}
                        }
                    }
                }
                _ => {}
            }
        }
        let tr = types.get(&receiver)?;
        if !matches!(tr.name.as_str(), "Ref" | "MutRef") {
            return Some(tr.clone());
        }
        Self::new(tr.type_args.first()?)
            .ok()?
            .parse_type_ref(false)
            .ok()
    }

    /// Recognize a partially typed offsetOf argument with the normal type parser.
    pub fn offset_completion(prefix: &str) -> Option<TypeRef> {
        let (head, partial) = prefix.rsplit_once('"')?;
        if !partial.chars().all(|c| c.is_alphanumeric() || c == '_') {
            return None;
        }
        let mut parser = Self::new(head).ok()?;
        let i = parser
            .tokens
            .iter()
            .rposition(|t| matches!(&t.token,Token::Ident(s) if s=="offsetOf"))?;
        if i > 0 && parser.tokens[i - 1].token == Token::Dot {
            return None;
        }
        parser.pos = i + 1;
        if !parser.check_op("<") {
            return None;
        }
        parser.advance();
        let tr = parser.parse_type_ref(false).ok()?;
        if !parser.check_op(">") {
            return None;
        }
        parser.advance();
        parser.expect(&Token::LParen, "(").ok()?;
        parser.at_end().then_some(tr)
    }
}
