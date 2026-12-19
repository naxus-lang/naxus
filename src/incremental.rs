//! Read the manifest first. A hit needs only the IR, a miss only the AST packs.
//! Each successful edit adds a pack of newly parsed sources, never rewriting
//! the immutable packs still referenced by other source files.
use naxus_syntax::{
    ast::SourceFile,
    load::{self, SourceLoader},
    parser::Parser,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    collections::{BTreeMap, BTreeSet},
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

type Hash = [u8; 32];

#[derive(Serialize, Deserialize)]
struct Import {
    from: PathBuf,
    path: String,
    directory: bool,
    files: Vec<PathBuf>,
}

#[derive(Default, Serialize, Deserialize)]
struct Inputs {
    entry: PathBuf,
    stack: bool,
    output_mode: u8,
    sources: BTreeMap<PathBuf, Hash>,
    imports: Vec<Import>,
}

impl Inputs {
    fn unchanged(&self, read: &mut HashMap<PathBuf, (String, Hash)>) -> bool {
        self.sources.iter().all(|(path, hash)| {
            fs::read_to_string(path).is_ok_and(|source| {
                let current: Hash = Sha256::digest(source.as_bytes()).into();
                read.insert(path.clone(), (source, current));
                current == *hash
            })
        }) && self.imports.iter().all(|i| {
            load::import_files(&i.from, &i.path, i.directory).is_ok_and(|files| files == i.files)
        })
    }
}

type AstPack = BTreeMap<Hash, Vec<u8>>;

#[derive(Default, Serialize, Deserialize)]
struct Manifest {
    #[serde(skip)]
    inputs: Inputs,
    packs: Vec<Hash>,
    content_id: Hash,
    warnings: Vec<String>,
}

fn action_id(bytes: &[u8]) -> Hash {
    let mut hash = Sha256::new();
    hash.update(env!("NAXUS_BUILD_ID"));
    hash.update(crate::codegen::target_header().unwrap_or_default());
    hash.update(bytes);
    hash.finalize().into()
}

impl Manifest {
    fn read(dir: &Path) -> Option<Self> {
        let data = fs::read(dir.join("manifest")).ok()?;
        // The action ID depends on inputs only, independent of packing history.
        let (id, rest) = data.split_at_checked(32)?;
        let (size, rest) = rest.split_at_checked(8)?;
        let len = usize::try_from(u64::from_le_bytes(size.try_into().ok()?)).ok()?;
        let (inputs, rest) = rest.split_at_checked(len)?;
        let (checksum, outputs) = rest.split_at_checked(32)?;
        if id != action_id(inputs) || checksum != &Sha256::digest(outputs)[..] {
            return None;
        }
        let mut manifest: Self = postcard::from_bytes(outputs).ok()?;
        manifest.inputs = postcard::from_bytes(inputs).ok()?;
        Some(manifest)
    }

    fn publish(&self, dir: &Path) -> io::Result<()> {
        let inputs = postcard::to_allocvec(&self.inputs).map_err(io::Error::other)?;
        let outputs = postcard::to_allocvec(self).map_err(io::Error::other)?;
        replace(
            &dir.join("manifest"),
            &[
                &action_id(&inputs),
                &(inputs.len() as u64).to_le_bytes(),
                &inputs,
                &Sha256::digest(&outputs),
                &outputs,
            ],
        )
    }
}

fn pack_path(dir: &Path, hash: &Hash) -> PathBuf {
    let digest = sha2::digest::Output::<Sha256>::from(*hash);
    dir.join(format!("{digest:x}.ast"))
}

fn checked_read(path: &Path, hash: &Hash) -> Option<Vec<u8>> {
    let data = fs::read(path).ok()?;
    (Sha256::digest(&data)[..] == hash[..]).then_some(data)
}

fn replace(path: &Path, parts: &[&[u8]]) -> io::Result<()> {
    let temp = path.with_extension(format!("{}.tmp", std::process::id()));
    let mut file = fs::File::create_new(&temp)?;
    let result = (|| {
        for bytes in parts {
            file.write_all(bytes)?;
        }
        drop(file);
        fs::rename(&temp, path)
    })();
    if result.is_err() {
        let _ = fs::remove_file(temp);
    }
    result
}

#[derive(Default)]
pub struct Cache {
    path: PathBuf,
    read: HashMap<PathBuf, (String, Hash)>,
    previous: HashMap<Hash, (Hash, Vec<u8>)>,
    old_packs: Vec<Hash>,
    reused: BTreeSet<Hash>,
    pending: AstPack,
    next: Manifest,
    hits: usize,
    lex: Duration,
    parse: Duration,
    restore: Duration,
    enabled: bool,
}

impl Cache {
    pub fn open(entry: &Path, stack: bool, mode_id: u8) -> Self {
        let Ok(entry) = entry.canonicalize() else {
            return Self::default();
        };
        let key = Sha256::digest(entry.as_os_str().as_encoded_bytes());
        let mode = if stack { "stack" } else { "arena" };
        let path = Path::new(".naxus/cache/v2").join(format!("{key:x}-{mode}"));
        if path.is_symlink() {
            return Self::default();
        }
        let mut cache = Self {
            path,
            enabled: true,
            ..Self::default()
        };
        cache.next.inputs.entry = entry;
        cache.next.inputs.stack = stack;
        cache.next.inputs.output_mode = mode_id;
        cache
    }

    /// Remove only artifacts identified by this entry's valid cache manifest.
    pub fn clean_entry(entry: &Path) -> io::Result<()> {
        let cache = Self::open(entry, false, 0);
        if !cache.enabled {
            return Ok(());
        }
        let dir = &cache.path;
        let Some(old) = Manifest::read(dir) else {
            return Ok(());
        };
        if old.inputs.entry != cache.next.inputs.entry {
            return Ok(());
        }
        for (path, hash) in old
            .packs
            .iter()
            .map(|h| (pack_path(dir, h), h))
            .chain([(dir.join("module.ll"), &old.content_id)])
        {
            if checked_read(&path, hash).is_some() {
                fs::remove_file(path)?;
            }
        }
        fs::remove_file(dir.join("manifest"))
    }

    pub fn lookup(&mut self) -> Option<String> {
        if !self.enabled {
            return None;
        }
        let old = Manifest::read(&self.path)?;
        if old.inputs.output_mode != self.next.inputs.output_mode
            || old.inputs.entry != self.next.inputs.entry
            || old.inputs.stack != self.next.inputs.stack
        {
            return None;
        }
        self.old_packs = old.packs;
        if old.inputs.unchanged(&mut self.read) {
            let bytes = checked_read(&self.path.join("module.ll"), &old.content_id)?;
            let ir = String::from_utf8(bytes).ok()?;
            for warning in old.warnings {
                eprintln!("{warning}");
            }
            return Some(ir);
        }
        // The original AST has no bound names or source path. Only files with
        // identical source bytes can reuse it, regardless of their location.
        for hash in &self.old_packs {
            if let Some(bytes) = checked_read(&pack_path(&self.path, hash), hash)
                && let Ok(pack) = postcard::from_bytes::<AstPack>(&bytes)
            {
                self.previous
                    .extend(pack.into_iter().map(|(key, ast)| (key, (*hash, ast))));
            }
        }
        None
    }

    pub fn warn(&mut self, warning: &naxus_syntax::Diagnostic) {
        eprintln!("{warning}");
        self.next.warnings.push(warning.to_string());
    }

    pub fn stats(&self) {
        eprintln!(
            "cache miss reused={} parsed={} lex_us={} parse_us={} restore_us={}",
            self.hits,
            self.next.inputs.sources.len() - self.hits,
            self.lex.as_micros(),
            self.parse.as_micros(),
            self.restore.as_micros()
        );
    }

    pub fn save(mut self, ir: String) -> bool {
        self.enabled && self.store(&ir).is_ok()
    }

    fn store(&mut self, ir: &str) -> io::Result<()> {
        fs::create_dir_all(&self.path)?;
        if !self.pending.is_empty() {
            let bytes = postcard::to_allocvec(&self.pending).map_err(io::Error::other)?;
            let hash = Sha256::digest(&bytes).into();
            replace(&pack_path(&self.path, &hash), &[&bytes])?;
            self.reused.insert(hash);
        }
        self.next.packs.extend(self.reused.iter().copied());
        self.next.content_id = Sha256::digest(ir.as_bytes()).into();
        replace(&self.path.join("module.ll"), &[ir.as_bytes()])?;
        // Publish last. A racing reader must validate every artifact it uses.
        self.next.publish(&self.path)?;
        for hash in &self.old_packs {
            if !self.reused.contains(hash) {
                let _ = fs::remove_file(pack_path(&self.path, hash));
            }
        }
        Ok(())
    }
}

impl SourceLoader for Cache {
    fn read(&mut self, path: &Path) -> io::Result<String> {
        if let Some((source, hash)) = self.read.remove(path) {
            self.next.inputs.sources.insert(path.to_owned(), hash);
            Ok(source)
        } else {
            fs::read_to_string(path)
        }
    }

    fn parse(&mut self, path: &Path, source: &str) -> Result<SourceFile, (usize, &'static str)> {
        let hash = *self
            .next
            .inputs
            .sources
            .entry(path.to_owned())
            .or_insert_with(|| Sha256::digest(source.as_bytes()).into());
        if let Some((pack, bytes)) = self.previous.remove(&hash) {
            let start = Instant::now();
            if let Ok(unit) = postcard::from_bytes(&bytes) {
                self.restore += start.elapsed();
                self.reused.insert(pack);
                self.hits += 1;
                return Ok(unit);
            }
        }
        let start = Instant::now();
        let mut parser = Parser::new(source).map_err(|e| (e.line, e.message))?;
        self.lex += start.elapsed();
        let start = Instant::now();
        let unit = parser
            .parse_source_file()
            .map_err(|e| (e.line, e.message))?;
        self.parse += start.elapsed();
        if let Ok(bytes) = postcard::to_allocvec(&unit) {
            self.pending.insert(hash, bytes);
        }
        Ok(unit)
    }

    fn imported(&mut self, from: &Path, path: &str, directory: bool, files: &[PathBuf]) {
        self.next.inputs.imports.push(Import {
            from: from.to_owned(),
            path: path.to_owned(),
            directory,
            files: files.to_owned(),
        });
    }
}
