//! Read folder-link metadata through the Windows Shell, without executing links,
//! resolving moved targets, showing dialogs, or invoking an associated program.
use std::{
    ffi::c_void,
    fs,
    os::windows::ffi::OsStrExt,
    path::{Path, PathBuf},
    ptr,
};

#[repr(C)]
struct Guid {
    first: u32,
    second: u16,
    third: u16,
    rest: [u8; 8],
}
const fn shell_guid(first: u32) -> Guid {
    Guid {
        first,
        second: 0,
        third: 0,
        rest: [0xc0, 0, 0, 0, 0, 0, 0, 0x46],
    }
}
const SHELL_LINK: Guid = shell_guid(0x00021401);
const SHELL_LINK_W: Guid = shell_guid(0x000214f9);
const PERSIST_FILE: Guid = shell_guid(0x0000010b);

#[repr(C)]
struct UnknownVtable {
    query: unsafe extern "system" fn(*mut c_void, *const Guid, *mut *mut c_void) -> i32,
    _add_ref: unsafe extern "system" fn(*mut c_void) -> u32,
    release: unsafe extern "system" fn(*mut c_void) -> u32,
}
// Layouts follow IShellLinkWVtbl / IPersistFileVtbl in the Windows SDK.
#[repr(C)]
struct LinkVtable {
    unknown: UnknownVtable,
    get_path: unsafe extern "system" fn(*mut c_void, *mut u16, i32, *mut c_void, u32) -> i32,
    _unused: [usize; 6], // GetIDList through SetWorkingDirectory
    get_arguments: unsafe extern "system" fn(*mut c_void, *mut u16, i32) -> i32,
    _set_arguments: unsafe extern "system" fn(*mut c_void, *const u16) -> i32,
    _later_methods: [usize; 8],
    _set_path: unsafe extern "system" fn(*mut c_void, *const u16) -> i32,
}
#[repr(C)]
struct PersistVtable {
    unknown: UnknownVtable,
    _get_class_id: usize,
    _is_dirty: usize,
    load: unsafe extern "system" fn(*mut c_void, *const u16, u32) -> i32,
    _save: unsafe extern "system" fn(*mut c_void, *const u16, i32) -> i32,
}
#[repr(C)]
struct Interface<V> {
    vtable: *const V,
}
struct Object<V>(*mut Interface<V>);
impl<V> Drop for Object<V> {
    fn drop(&mut self) {
        // Both COM interfaces start with IUnknown and own one reference here.
        unsafe {
            ((*(*self.0).vtable.cast::<UnknownVtable>()).release)(self.0.cast());
        }
    }
}
#[link(name = "ole32")]
unsafe extern "system" {
    fn CoInitializeEx(reserved: *mut c_void, mode: u32) -> i32;
    fn CoUninitialize();
    fn CoCreateInstance(
        class: *const Guid,
        outer: *mut c_void,
        context: u32,
        iid: *const Guid,
        object: *mut *mut c_void,
    ) -> i32;
}
#[link(name = "kernel32")]
unsafe extern "system" {
    fn ExpandEnvironmentStringsW(input: *const u16, output: *mut u16, count: u32) -> u32;
}

pub(super) struct FolderLinks {
    initialized: bool,
    usable: bool,
}
impl FolderLinks {
    #[cfg(test)]
    pub fn write_fixture(&self, file: &Path, target: &Path, arguments: &str) -> bool {
        let wide = |path: &std::ffi::OsStr| path.encode_wide().chain(Some(0)).collect::<Vec<_>>();
        let file = wide(file.as_os_str());
        let target = wide(target.as_os_str());
        let args = wide(std::ffi::OsStr::new(arguments));
        let mut raw = ptr::null_mut();
        if !self.usable
            || unsafe { CoCreateInstance(&SHELL_LINK, ptr::null_mut(), 1, &SHELL_LINK_W, &mut raw) }
                < 0
            || raw.is_null()
        {
            return false;
        }
        let link = Object(raw.cast::<Interface<LinkVtable>>());
        if unsafe { ((*(*link.0).vtable)._set_path)(raw, target.as_ptr()) } < 0
            || unsafe { ((*(*link.0).vtable)._set_arguments)(raw, args.as_ptr()) } < 0
        {
            return false;
        }
        let mut persist = ptr::null_mut();
        if unsafe { ((*(*link.0).vtable).unknown.query)(raw, &PERSIST_FILE, &mut persist) } < 0
            || persist.is_null()
        {
            return false;
        }
        let persist = Object(persist.cast::<Interface<PersistVtable>>());
        unsafe { ((*(*persist.0).vtable)._save)(persist.0.cast(), file.as_ptr(), 1) >= 0 }
    }

    pub fn new() -> Self {
        let result = unsafe { CoInitializeEx(ptr::null_mut(), 0) };
        Self {
            initialized: result >= 0,
            usable: result >= 0 || result == -2147417850,
        }
    }

    pub fn target(&self, path: &Path) -> Option<PathBuf> {
        if !self.usable || fs::metadata(path).ok()?.len() > 1024 * 1024 {
            return None;
        }
        let path = path.canonicalize().ok()?;
        let filename: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
        if filename[..filename.len() - 1].contains(&0) {
            return None;
        }
        let mut raw = ptr::null_mut();
        // This is the fixed OS ShellLink class; the file cannot select a COM class.
        if unsafe { CoCreateInstance(&SHELL_LINK, ptr::null_mut(), 1, &SHELL_LINK_W, &mut raw) } < 0
            || raw.is_null()
        {
            return None;
        }
        let link = Object(raw.cast::<Interface<LinkVtable>>());
        let mut persist = ptr::null_mut();
        if unsafe { ((*(*link.0).vtable).unknown.query)(raw, &PERSIST_FILE, &mut persist) } < 0
            || persist.is_null()
        {
            return None;
        }
        let persist = Object(persist.cast::<Interface<PersistVtable>>());
        // STGM_READ | STGM_SHARE_DENY_WRITE. Never call Save, Resolve or ShellExecute.
        if unsafe { ((*(*persist.0).vtable).load)(persist.0.cast(), filename.as_ptr(), 0x20) } < 0 {
            return None;
        }
        let mut arguments = [0u16; 1024];
        if unsafe {
            ((*(*link.0).vtable).get_arguments)(raw, arguments.as_mut_ptr(), arguments.len() as i32)
        } < 0
            || arguments[0] != 0
        {
            return None;
        }
        let mut target = vec![0u16; 32768];
        if unsafe {
            ((*(*link.0).vtable).get_path)(
                raw,
                target.as_mut_ptr(),
                target.len() as i32,
                ptr::null_mut(),
                4,
            )
        } != 0
            || target[0] == 0
        {
            return None;
        }
        let needed = unsafe { ExpandEnvironmentStringsW(target.as_ptr(), ptr::null_mut(), 0) };
        if needed == 0 || needed > 32768 {
            return None;
        }
        let mut expanded = vec![0u16; needed as usize];
        let written =
            unsafe { ExpandEnvironmentStringsW(target.as_ptr(), expanded.as_mut_ptr(), needed) };
        if written == 0 || written > needed {
            return None;
        }
        use std::os::windows::ffi::OsStringExt;
        let end = expanded.iter().position(|ch| *ch == 0)?;
        let destination = PathBuf::from(std::ffi::OsString::from_wide(&expanded[..end]));
        (destination.is_absolute() && destination.is_dir()).then_some(destination)
    }
}
impl Drop for FolderLinks {
    fn drop(&mut self) {
        if self.initialized {
            unsafe {
                CoUninitialize();
            }
        }
    }
}
