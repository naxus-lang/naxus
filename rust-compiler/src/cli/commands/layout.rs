use crate::driver::{Timings, analyze};
use std::path::Path;

pub(super) fn run(args: &[String], timing: &mut Timings) -> Result<(), String> {
    let [input] = args else {
        return Err("naxus layout <main.nx>".into());
    };
    let checked = analyze(Path::new(input), timing)?;
    for (name, decl, layout) in checked.layouts() {
        println!(
            "{name} size={} align={} stride={}",
            layout.size,
            layout.align,
            layout.stride()
        );
        for (field, pos) in decl.fields.iter().zip(&layout.fields) {
            println!("  {} @ {}", field.name, pos.offset);
        }
    }
    Ok(())
}
