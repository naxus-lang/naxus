//! Load the SDK's private backend only for project builds and doctor.
use std::{
    env,
    ffi::{CStr, CString, c_char, c_int, c_void},
    path::Path,
};

unsafe extern "C" {
    fn dlopen(path: *const c_char, flags: c_int) -> *mut c_void;
    fn dlerror() -> *const c_char;
    fn dlsym(handle: *mut c_void, name: *const c_char) -> *mut c_void;
}

const VERSION: &str = include_str!("../../../backend/llvm/VERSION");
type Emit = unsafe extern "C" fn(*const c_char, *const c_char, c_int) -> c_int;

fn path_string(path: &Path) -> Result<CString, String> {
    CString::new(path.as_os_str().as_encoded_bytes()).map_err(|_| "LLVM: invalid path".into())
}

fn load(root: &Path) -> Result<Emit, String> {
    let exe = env::current_exe().map_err(|e| e.to_string())?;
    let dir = if exe.parent() == Some(root.join("bin").as_path()) {
        "lib"
    } else {
        "target/backend"
    };
    let file = root.join(dir).join("libnaxus_llvm.dylib");
    let path = path_string(&file)?;
    // SAFETY: fixed versioned C ABI from backend/llvm/src/llvm.c. Keep the library loaded for
    // the CLI process lifetime so its functions and LLVM globals remain valid.
    unsafe {
        let handle = dlopen(path.as_ptr(), 2 | 4); // Darwin RTLD_NOW | RTLD_LOCAL
        if handle.is_null() {
            let error = dlerror();
            let why = if error.is_null() {
                "dlopen failed".into()
            } else {
                CStr::from_ptr(error).to_string_lossy()
            };
            return Err(format!("LLVM backend {}: {why}", file.display()));
        }
        let version = dlsym(handle, c"nx_llvm_version_v1".as_ptr());
        let emit = dlsym(handle, c"nx_llvm_emit_v2".as_ptr());
        if version.is_null() || emit.is_null() {
            return Err("LLVM backend ABI v2 が必要です".into());
        }
        let get_version =
            std::mem::transmute::<*mut c_void, unsafe extern "C" fn() -> *const c_char>(version);
        let actual = CStr::from_ptr(get_version()).to_string_lossy();
        if actual != VERSION.trim() {
            return Err(format!(
                "LLVM backend: expected {}, found {actual}",
                VERSION.trim()
            ));
        }
        Ok(std::mem::transmute::<*mut c_void, Emit>(emit))
    }
}

pub fn doctor(root: &Path) -> Result<(), String> {
    load(root)?;
    println!("LLVM {} (Naxus SDK, arm64-apple-macos)", VERSION.trim());
    Ok(())
}

pub fn emit(root: &Path, ir: &Path, object: &Path, level: u8) -> Result<(), String> {
    let emit = load(root)?;
    let input = path_string(ir)?;
    let output = path_string(object)?;
    // SAFETY: both paths remain valid until the synchronous backend returns.
    if unsafe { emit(input.as_ptr(), output.as_ptr(), level.into()) } != 0 {
        return Err(format!("LLVM オブジェクト生成失敗: {}", ir.display()));
    }
    Ok(())
}
