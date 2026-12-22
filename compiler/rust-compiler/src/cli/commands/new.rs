use naxus_syntax::manifest::validate_name;
use std::{fs, path::Path};
const HELLO: &[(&str, &str)] = &[
    ("src/main.nx", include_str!("../../../../examples/main.nx")),
    (
        "src/greeting-service.nx",
        "class GreetingService {\n  text() {\n    return \"Hello, Naxus!\";\n  }\n}\n",
    ),
    (
        "src/greeting-service.test.nx",
        include_str!("../../templates/greeting-service.test.nx"),
    ),
    (
        "spec/greeting.spec.nx",
        include_str!("../../templates/greeting.spec.nx"),
    ),
];

const HTTP: &[(&str, &str)] = &[
    ("src/main.nx", include_str!("../../templates/http/main.nx")),
    (
        "src/http-config.nx",
        include_str!("../../templates/http/http-config.nx"),
    ),
    (
        "src/health-controller.nx",
        include_str!("../../templates/http/health-controller.nx"),
    ),
    (
        "src/health-service.nx",
        include_str!("../../templates/http/health-service.nx"),
    ),
    (
        "src/health-service.test.nx",
        include_str!("../../templates/http/health-service.test.nx"),
    ),
    (
        "spec/health.spec.nx",
        include_str!("../../templates/http/health.spec.nx"),
    ),
];

pub(super) fn run(args: &[String]) -> Result<(), String> {
    let (name, files) = match args {
        [name] => (name, HELLO),
        [name, flag, template] if flag == "--template" && template == "http" => (name, HTTP),
        _ => return Err("naxus new <name> [--template http]".into()),
    };
    validate_name(name)?;
    let root = Path::new(name);
    fs::create_dir(root).map_err(|e| format!("{name}: {e}"))?;
    for dir in ["src", "spec"] {
        fs::create_dir(root.join(dir)).map_err(|e| e.to_string())?;
    }
    let manifest =
        format!("name = \"{name}\"\nversion = \"0.1.0\"\n\n[paths]\n\"@app\" = \"./src\"\n");
    let common = [
        ("naxus.toml", manifest.as_str()),
        (".gitignore", "/out/\n/.naxus/\n"),
    ];
    for &(file, text) in common.iter().chain(files) {
        fs::write(root.join(file), text).map_err(|e| format!("{name}/{file}: {e}"))?;
    }
    println!("cd {name}\nnaxus run");
    Ok(())
}
