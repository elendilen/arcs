//! Stable C ABI for the local file storage subset. Every entry catches Rust
//! panics and copies errors to caller-owned memory; none unwind into C++.
use crate::store_impl::local_filesystem as store;
use std::{ffi::CStr, io, os::raw::c_char, path::Path};

fn run(error: *mut c_char, capacity: usize, action: impl FnOnce() -> io::Result<()>) -> i32 {
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(action));
    let message = match result {
        Ok(Ok(())) => return 0,
        Ok(Err(e)) => e.to_string(),
        Err(_) => "Rust file operation panicked".to_owned(),
    };
    if !error.is_null() && capacity > 0 {
        let bytes = message.as_bytes();
        let length = bytes.len().min(capacity - 1);
        unsafe {
            std::ptr::copy_nonoverlapping(bytes.as_ptr(), error.cast::<u8>(), length);
            *error.add(length) = 0;
        }
    }
    -1
}

unsafe fn path<'a>(raw: *const c_char) -> io::Result<&'a Path> {
    if raw.is_null() {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "null path"));
    }
    let text = CStr::from_ptr(raw).to_str()
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "path must be UTF-8"))?;
    Ok(Path::new(text))
}

#[no_mangle]
pub unsafe extern "C" fn arcs_store_size(
    name: *const c_char, out: *mut u64, error: *mut c_char, capacity: usize,
) -> i32 {
    run(error, capacity, || {
        if out.is_null() {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "null size output"));
        }
        *out = store::size(path(name)?)?;
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn arcs_store_read_range(
    name: *const c_char, offset: u64, buffer: *mut u8, length: usize,
    error: *mut c_char, capacity: usize,
) -> i32 {
    run(error, capacity, || {
        if length > isize::MAX as usize || (buffer.is_null() && length > 0) {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "invalid read buffer"));
        }
        let slice = if length == 0 { &mut [] } else {
            std::slice::from_raw_parts_mut(buffer, length)
        };
        store::read_range(path(name)?, slice, offset)
    })
}

#[no_mangle]
pub unsafe extern "C" fn arcs_store_write_new(
    name: *const c_char, buffer: *const u8, length: usize,
    error: *mut c_char, capacity: usize,
) -> i32 {
    run(error, capacity, || {
        if length > isize::MAX as usize || (buffer.is_null() && length > 0) {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "invalid write buffer"));
        }
        let slice = if length == 0 { &[] } else {
            std::slice::from_raw_parts(buffer, length)
        };
        store::write_new(path(name)?, slice)
    })
}

#[no_mangle]
pub unsafe extern "C" fn arcs_store_sync(
    name: *const c_char, error: *mut c_char, capacity: usize,
) -> i32 {
    run(error, capacity, || store::sync(path(name)?))
}
