//! Inspect the actual link selector without loading LLVM or probing a local SDK.
#[path = "../../rust-compiler/src/native/runtime/plan.rs"]
mod plan;
use plan::Input;
use std::io::Read;

fn main() -> Result<(), String> {
    let mut ir = String::new();
    std::io::stdin().read_to_string(&mut ir).unwrap();
    for input in plan::select(&ir, false)? {
        match input {
            Input::Unit(name) => println!("runtime/naxus_{name}.c"),
            Input::Source(path) => println!("{path}"),
            Input::Flag(flag) => println!("{flag}"),
            Input::OpenSsl => println!("-I/openssl/include\n-L/openssl/lib"),
            Input::Libpq => println!("-I/pg/include\n-L/pg/lib\n-lpq"),
        }
    }
    Ok(())
}
