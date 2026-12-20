use super::{Stage, fs};

#[test]
fn restores_the_entire_set_after_a_partial_publish() {
    let dir = std::env::temp_dir().join(format!("naxus-rollback-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let files = ["first".to_owned(), "second".to_owned()];
    for name in &files {
        fs::write(dir.join(name), name).unwrap();
    }
    let stage = Stage::begin(&dir, ".stage").unwrap();
    fs::write(stage.path.join("first"), "changed").unwrap();
    // A missing staged file forces the second installation to fail.
    assert!(stage.publish(&files, &files).is_err());
    for name in &files {
        assert_eq!(&fs::read_to_string(dir.join(name)).unwrap(), name);
    }
    assert!(!dir.join(".stage").exists());
    fs::remove_dir_all(dir).unwrap();
}
