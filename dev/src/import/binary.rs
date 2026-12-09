//! Validate binary framing before the decoder can allocate or inspect a chunk.
use crate::control::MAX_INPUT_BYTES;
use std::io::{self, Read};

const MAX_BINARY_INSTANCES: u32 = 1_000_000;
const MAX_BINARY_CLASSES: u32 = 200_000;

enum Phase {
    FileHeader,
    ChunkHeader,
    Body(u64),
}

pub(super) struct FrameReader<R> {
    input: R,
    phase: Phase,
    wire_remaining: u64,
    decoded_bytes: u64,
    header: [u8; 32],
    start: usize,
    end: usize,
    failed: bool,
}

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn word(bytes: &[u8]) -> u32 {
    u32::from_le_bytes(bytes.try_into().expect("fixed-size header field"))
}

impl<R: Read> FrameReader<R> {
    pub(super) fn new(input: R, file_bytes: u64) -> Self {
        Self {
            input,
            phase: Phase::FileHeader,
            wire_remaining: file_bytes,
            decoded_bytes: 0,
            header: [0; 32],
            start: 0,
            end: 0,
            failed: false,
        }
    }

    fn load_header(&mut self, count: usize) -> io::Result<()> {
        if self.wire_remaining < count as u64 {
            return Err(invalid("Binary file is truncated: incomplete header"));
        }
        self.input.read_exact(&mut self.header[..count])?;
        self.wire_remaining -= count as u64;
        self.start = 0;
        self.end = count;
        Ok(())
    }

    fn file_header(&mut self) -> io::Result<()> {
        self.load_header(32)?;
        if &self.header[..14] != b"<roblox!\x89\xff\r\n\x1a\n"
            || self.header[14..16] != [0, 0]
            || self.header[24..32] != [0; 8]
        {
            return Err(invalid("Unsupported or invalid Roblox binary header"));
        }
        if word(&self.header[16..20]) > MAX_BINARY_CLASSES
            || word(&self.header[20..24]) > MAX_BINARY_INSTANCES
        {
            return Err(invalid(
                "Binary header exceeds 200000 classes or 1000000 scene instances",
            ));
        }
        self.phase = Phase::ChunkHeader;
        Ok(())
    }

    fn chunk_header(&mut self) -> io::Result<()> {
        self.load_header(16)?;
        let compressed = word(&self.header[4..8]);
        let decoded = word(&self.header[8..12]);
        if self.header[12..16] != [0; 4] {
            return Err(invalid("Invalid reserved field in binary chunk header"));
        }
        let wire_bytes = if compressed == 0 { decoded } else { compressed };
        if u64::from(wire_bytes) > self.wire_remaining {
            return Err(invalid(
                "Binary file is truncated: incomplete chunk payload",
            ));
        }
        // rbx_binary 3.0.0 inspects the first four compression bytes directly.
        // Report its unsupported short block instead of letting it panic.
        if compressed != 0 && compressed < 4 {
            return Err(invalid(
                "Unsupported compressed binary chunk shorter than 4 bytes",
            ));
        }
        self.decoded_bytes += u64::from(decoded);
        if self.decoded_bytes > MAX_INPUT_BYTES {
            return Err(invalid(
                "Binary chunks exceed the supported 512 MiB decoded-byte limit",
            ));
        }
        self.phase = Phase::Body(u64::from(wire_bytes));
        Ok(())
    }
}

impl<R: Read> FrameReader<R> {
    fn read_inner(&mut self, bytes: &mut [u8]) -> io::Result<usize> {
        if bytes.is_empty() {
            return Ok(0);
        }
        loop {
            if self.start < self.end {
                let count = bytes.len().min(self.end - self.start);
                bytes[..count].copy_from_slice(&self.header[self.start..self.start + count]);
                self.start += count;
                return Ok(count);
            }
            match self.phase {
                Phase::FileHeader => self.file_header()?,
                Phase::ChunkHeader => {
                    if self.wire_remaining == 0 {
                        return Ok(0);
                    }
                    self.chunk_header()?;
                }
                Phase::Body(0) => self.phase = Phase::ChunkHeader,
                Phase::Body(remaining) => {
                    let count = bytes.len().min(remaining as usize);
                    let read = self.input.read(&mut bytes[..count])?;
                    if read == 0 {
                        return Err(io::Error::new(
                            io::ErrorKind::UnexpectedEof,
                            "Binary file is truncated while reading chunk payload",
                        ));
                    }
                    self.wire_remaining -= read as u64;
                    self.phase = Phase::Body(remaining - read as u64);
                    return Ok(read);
                }
            }
        }
    }
}

impl<R: Read> Read for FrameReader<R> {
    fn read(&mut self, bytes: &mut [u8]) -> io::Result<usize> {
        if bytes.is_empty() {
            return Ok(0);
        }
        if self.failed {
            return Err(invalid("Binary validation failed; reopen input to retry"));
        }
        match self.read_inner(bytes) {
            Err(error) => {
                if error.kind() != io::ErrorKind::Interrupted {
                    self.failed = true;
                }
                Err(error)
            }
            result => result,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn header() -> Vec<u8> {
        let mut bytes = b"<roblox!\x89\xff\r\n\x1a\n".to_vec();
        bytes.extend([0; 18]);
        bytes
    }
    fn chunk(bytes: &mut Vec<u8>, compressed: u32, decoded: u32, body: &[u8]) {
        bytes.extend(b"META");
        bytes.extend(compressed.to_le_bytes());
        bytes.extend(decoded.to_le_bytes());
        bytes.extend([0; 4]);
        bytes.extend(body);
    }
    #[test]
    fn short_compressed_and_truncated_chunks_return_errors_before_their_header_is_exposed() {
        for (compressed, decoded, body) in [(1, 4, vec![0]), (0, 8, vec![0; 4]), (8, 4, vec![0; 4])]
        {
            let mut input = header();
            chunk(&mut input, compressed, decoded, &body);
            let mut reader = FrameReader::new(Cursor::new(&input), input.len() as u64);
            let mut forwarded = [0; 32];
            reader.read_exact(&mut forwarded).unwrap();
            assert!(reader.read(&mut [0]).is_err());
            assert!(reader.read(&mut [0]).is_err());
        }
    }
    #[test]
    fn scene_count_limit_precedes_forwarding_the_file_header() {
        let mut input = header();
        input[20..24].copy_from_slice(&(MAX_BINARY_INSTANCES + 1).to_le_bytes());
        let mut reader = FrameReader::new(Cursor::new(&input), input.len() as u64);
        let mut forwarded = [99; 32];
        assert!(reader.read(&mut forwarded).is_err());
        assert_eq!(forwarded, [99; 32]);
        assert!(reader.read(&mut forwarded).is_err());
        assert_eq!(forwarded, [99; 32]);
    }
    #[test]
    fn decoded_budget_accumulates_across_compressed_chunk_headers_without_allocating_payloads() {
        let mut input = header();
        chunk(&mut input, 4, MAX_INPUT_BYTES as u32, &[1; 4]);
        chunk(&mut input, 4, 1, &[1; 4]);
        let mut reader = FrameReader::new(Cursor::new(&input), input.len() as u64);
        reader.read_exact(&mut [0; 52]).unwrap();
        assert!(
            reader
                .read(&mut [0])
                .unwrap_err()
                .to_string()
                .contains("decoded-byte limit")
        );
    }
    #[test]
    fn actual_early_eof_is_an_error_even_if_the_initial_size_was_larger() {
        let mut input = header();
        chunk(&mut input, 0, 8, &[0; 4]);
        let mut reader = FrameReader::new(Cursor::new(&input), input.len() as u64 + 4);
        assert_eq!(reader.read(&mut []).unwrap(), 0);
        reader.read_exact(&mut [0; 52]).unwrap();
        assert_eq!(
            reader.read(&mut [0]).unwrap_err().kind(),
            io::ErrorKind::UnexpectedEof
        );
    }
}
