use std::time::Instant;

#[derive(Default)]
pub(crate) struct Timings {
    pub(crate) enabled: bool,
    starts: Vec<(&'static str, Instant)>,
}
impl Timings {
    pub(super) fn begin(&mut self, name: &'static str) {
        if self.enabled {
            self.starts.push((name, Instant::now()));
        }
    }
    pub(crate) fn finish(&mut self) {
        let Some(&(_, start)) = self.starts.first() else {
            return;
        };
        let end = Instant::now();
        self.starts.push(("total", end));
        for step in self.starts.windows(2) {
            eprintln!(
                "timing {} {} us",
                step[0].0,
                step[1].1.duration_since(step[0].1).as_micros()
            );
        }
        eprintln!("timing total {} us", end.duration_since(start).as_micros());
        self.starts.clear();
    }
}
impl Drop for Timings {
    fn drop(&mut self) {
        self.finish();
    }
}
