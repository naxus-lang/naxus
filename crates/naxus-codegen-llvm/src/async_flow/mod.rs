//! State of a single function's suspended tasks. Cleanup owns resource
//! lifetimes, while the group records where failure paths need later drops.
mod events;
mod frames;
mod queue;
mod resume;

pub(crate) struct Group {
    pub width: String,
    pub event_group: (i64, bool),
    pub parent: Option<Box<Group>>,
    // Group, lane count and dispatch block for a shared task body.
    pub batch: Option<(i64, i64, usize)>,
    pub dynamic: Option<Dynamic>,
    pub prelude: usize,
    pub first: usize,
    pub failures: Vec<Failure>,
}
pub(crate) struct Dynamic {
    pub storage: String,
    pub slots: std::collections::HashMap<String, String>,
}

#[derive(Default)]
pub(super) struct State {
    pub(crate) guard: Option<(bool, String, String)>,
    pub(crate) park_next: bool,
    pub(crate) events: bool,
    pub(crate) group: Option<Box<Group>>,
}

pub(crate) struct Failure {
    pub(crate) block: usize,
    pub(crate) position: usize,
    pub(crate) mark: Option<usize>,
}

impl Group {
    pub(crate) fn defer_failure(&mut self, block: usize, position: usize) {
        self.failures.push(Failure {
            block,
            position,
            mark: None,
        });
    }

    fn finish_task(&mut self, mark: usize) {
        for failure in self
            .failures
            .iter_mut()
            .rev()
            .take_while(|f| f.mark.is_none())
        {
            failure.mark = Some(mark);
        }
    }
}

impl State {
    pub(crate) fn pop_group(&mut self) -> Result<Box<Group>, String> {
        let mut group = self.group.take().ok_or("missing task group")?;
        self.group = group.parent.take();
        Ok(group)
    }
}

#[cfg(test)]
#[path = "resume.test.rs"]
mod tests;
