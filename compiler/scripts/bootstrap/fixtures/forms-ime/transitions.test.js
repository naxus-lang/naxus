// The same transition rules can be exercised without a DOM or a form.
{
  const ime = new NxComposition();
  function expect(actual, expected) {
    if (actual !== expected) throw Error("IME " + ime.phase + ": " + actual + " != " + expected);
  }
  ime.start("東京", 1);
  expect(ime.input(true, true), "ignore");
  expect(ime.input(false, true), "ignore");
  expect(ime.end("京都", 2), "commit");
  expect(ime.end("京都", 3), "restore");
  ime.start("京都", 4);
  expect(ime.end("京都", 5), "restore");

  ime.start("京都", 6);
  ime.cancel();
  expect(ime.composing, false);
  expect(ime.end("古い", 7), "restore");
  expect(ime.input(false, true), "commit");
  ime.start("京都", 8);
  ime.cancel();
  expect(ime.input(false, false), "restore");
  expect(ime.input(true, true), "restore");
  expect(ime.input(false, true), "commit");
  expect(ime.input(false, true), "commit");
  expect(ime.end("古い", 9), "restore");

  ime.start("ab", 10);
  ime.cancel();
  ime.start("", 12);
  expect(ime.end("途中", 11), "ignore");
  expect(ime.composing, true);
  expect(ime.end("大阪", 13), "commit");
  expect(ime.composing, false);
  ime.start("大阪", 14);
  ime.dispose();
  ime.cancel();
  ime.start("", 15);
  expect(ime.composing, false);
  expect(ime.end("破棄", 16), "ignore");
  expect(ime.input(false, true), "ignore");
}
