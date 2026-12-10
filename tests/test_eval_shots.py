from mintflow.eval_shots import Label, Span, evaluate


def test_precision_recall():
    labels = [Label("a.mp4", 0, 2, True), Label("a.mp4", 4, 6, True), Label("a.mp4", 2, 4, False)]
    shots = [
        Span("a.mp4", 0, 2, True),     # correct keep
        Span("a.mp4", 2, 4, True),     # wrong keep
        Span("a.mp4", 4, 6, False),    # wrong reject
        Span("b.mp4", 0, 3, True),     # unlabelled asset: ignored
    ]
    r = evaluate(labels, shots)
    assert r.shots == 3
    assert r.precision == 0.5
    assert r.recall == 0.5
    assert r.reject_precision == 0.0
