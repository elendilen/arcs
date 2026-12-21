// Adapted from NCBlob/lib/rust_part/src/store_impl/local_filesystem.rs.
// Keep every requested range as a separate open/seek/read_exact operation.
// Changes: explicit file paths, new-file writes, and an explicit sync step.
use std::{
    fs::{File, OpenOptions},
    io::{self, Read, Seek, SeekFrom, Write},
    path::Path,
};

fn reject_symlink(path: &Path) -> io::Result<()> {
    match std::fs::symlink_metadata(path) {
        Ok(meta) if meta.file_type().is_symlink() => Err(io::Error::new(
            io::ErrorKind::InvalidInput, "symbolic links are not storage blocks")),
        Ok(_) => Ok(()),
        Err(error) => Err(error),
    }
}

pub fn size(path: &Path) -> io::Result<u64> {
    reject_symlink(path)?;
    Ok(path.metadata()?.len())
}

pub fn read_range(path: &Path, buffer: &mut [u8], offset: u64) -> io::Result<()> {
    reject_symlink(path)?;
    let mut file = OpenOptions::new().read(true).open(path)?;
    let end = offset.checked_add(buffer.len() as u64)
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "range overflow"))?;
    if end > file.metadata()?.len() {
        return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "read range exceeds block"));
    }
    file.seek(SeekFrom::Start(offset))?;
    file.read_exact(buffer)
}

pub fn write_new(path: &Path, buffer: &[u8]) -> io::Result<()> {
    // create_new rejects both existing blocks and dangling symlinks. Recovery
    // never replaces a healthy/source file, even when a request is repeated.
    let mut file = OpenOptions::new().write(true).create_new(true).open(path)?;
    file.set_len(buffer.len() as u64)?;
    file.write_all(buffer)
}

pub fn sync(path: &Path) -> io::Result<()> {
    reject_symlink(path)?;
    File::open(path)?.sync_all()?;
    // A new recovery filename is part of completion: sync its directory too.
    if let Some(parent) = path.parent() {
        File::open(parent)?.sync_all()?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn range_boundaries_and_non_overwrite() {
        let root = std::env::temp_dir().join(format!("arcs-rust-store-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        let path = root.join("block");
        write_new(&path, b"abcdefgh").unwrap();
        assert!(write_new(&path, b"replace").is_err());
        let mut out = [0u8; 3];
        read_range(&path, &mut out, 2).unwrap();
        assert_eq!(&out, b"cde");
        assert!(read_range(&path, &mut out, 7).is_err());
        sync(&path).unwrap();
        assert_eq!(size(&path).unwrap(), 8);
        std::fs::remove_dir_all(root).unwrap();
    }
}
