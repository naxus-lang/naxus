//! Cache identity, dependency invalidation and content-checked AST packs.
use super::replace;
use naxus_syntax::load;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, HashMap},
    fs, io,
    path::{Path, PathBuf},
};

pub(super) type Hash = [u8; 32];

#[derive(Serialize, Deserialize)]
pub(super) struct Import {
    pub(super) from: PathBuf,
    pub(super) path: String,
    pub(super) directory: bool,
    pub(super) files: Vec<PathBuf>,
}

#[derive(Default, Serialize, Deserialize)]
pub(super) struct Inputs {
    pub(super) entry: PathBuf,
    pub(super) stack: bool,
    pub(super) output_mode: u8,
    pub(super) sources: BTreeMap<PathBuf, Hash>,
    pub(super) imports: Vec<Import>,
}

impl Inputs {
    pub(super) fn unchanged(&self, read: &mut HashMap<PathBuf, (String, Hash)>) -> bool {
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

pub(super) type AstPack = BTreeMap<Hash, Vec<u8>>;

#[derive(Default, Serialize, Deserialize)]
pub(super) struct Manifest {
    #[serde(skip)]
    pub(super) inputs: Inputs,
    pub(super) packs: Vec<Hash>,
    pub(super) content_id: Hash,
    pub(super) warnings: Vec<String>,
}

fn action_id(bytes: &[u8]) -> Hash {
    let mut hash = Sha256::new();
    hash.update(env!("NAXUS_BUILD_ID"));
    hash.update(crate::codegen::target_header().unwrap_or_default());
    hash.update(bytes);
    hash.finalize().into()
}

impl Manifest {
    pub(super) fn read(dir: &Path) -> Option<Self> {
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

    pub(super) fn publish(&self, dir: &Path) -> io::Result<()> {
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

pub(super) fn pack_path(dir: &Path, hash: &Hash) -> PathBuf {
    let digest = sha2::digest::Output::<Sha256>::from(*hash);
    dir.join(format!("{digest:x}.ast"))
}

pub(super) fn checked_read(path: &Path, hash: &Hash) -> Option<Vec<u8>> {
    let data = fs::read(path).ok()?;
    (Sha256::digest(&data)[..] == hash[..]).then_some(data)
}
