use super::*;

#[test]
fn checkpoint_order_matches_the_lowered_calls() {
    use Resume::*;
    let cases: &[(&str, Resume, &[i64])] = &[
        (
            "group",
            Group {
                width: 7,
                spawned: 1,
            },
            &[7, 1],
        ),
        (
            "nested",
            Nested {
                width: 7,
                spawned: 1,
                outer: 3,
                lane: 4,
                pc: 5,
            },
            &[7, 1, 3, 4, 5],
        ),
        (
            "batch",
            Batch {
                width: 7,
                checkpoints: 8,
            },
            &[7, 8],
        ),
        (
            "task",
            Task {
                lane: 4,
                checkpoints: 8,
            },
            &[4, 8],
        ),
        ("pause", Pause { lane: 4, pc: 5 }, &[4, 5]),
        (
            "wait",
            Wait {
                lane: 4,
                pc: 5,
                target: 2,
            },
            &[4, 5, 2],
        ),
        ("done", Done { lane: 4 }, &[4]),
        ("notify", Notify { lane: 4, parent: 6 }, &[4, 6]),
        ("complete", Complete { lane: 4 }, &[4]),
        ("join", Join { count: 7 }, &[7]),
    ];
    for &(tag, op, fields) in cases {
        let Stmt::Expr(Expr::Call { callee, mut args }) = op.marker(9) else {
            panic!()
        };
        assert_eq!(callee, format!("#resume:{tag}"));
        let actual: Vec<_> = args
            .iter()
            .map(|e| match e {
                Expr::Int(n) => *n,
                _ => panic!(),
            })
            .collect();
        assert_eq!(actual[0], 9);
        assert_eq!(&actual[1..], fields);
        assert_eq!(Resume::decode(&callee, &args), Ok((9, op)));
        assert!(Resume::decode(&callee, &args[1..]).is_err());
        args.push(Expr::Int(0));
        assert!(Resume::decode(&callee, &args).is_err());
    }
}

#[test]
fn linking_a_nested_group_keeps_outer_lane_and_program_counter() {
    let mut body = [
        Resume::Group {
            width: 3,
            spawned: 1,
        }
        .marker(2),
        pending_wait(0),
        yield_now(),
    ];
    let mut pc = 4;
    super::super::checkpoints(&mut body, 9, 6, &mut pc);
    let ops = body.map(|s| {
        let Stmt::Expr(Expr::Call { callee, args }) = s else {
            panic!()
        };
        Resume::decode(&callee, &args).unwrap()
    });
    assert_eq!(
        ops,
        [
            (
                2,
                Resume::Nested {
                    width: 3,
                    spawned: 1,
                    outer: 9,
                    lane: 6,
                    pc: 5
                }
            ),
            (
                9,
                Resume::Wait {
                    lane: 6,
                    pc: 6,
                    target: 0
                }
            ),
            (9, Resume::Pause { lane: 6, pc: 7 }),
        ]
    );
}
