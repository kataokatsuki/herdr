//! Measurement only: splits the time of one `pane.list` into CPU time and time off the CPU.

use std::io::Write;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

static LOOKUP_WALL_US: AtomicU64 = AtomicU64::new(0);
static LOOKUP_CPU_NS: AtomicU64 = AtomicU64::new(0);

pub(crate) struct Begun {
    path: std::ffi::OsString,
    wall: Instant,
    cpu_ns: u64,
}

fn thread_cpu_ns() -> u64 {
    #[cfg(unix)]
    {
        let mut time: libc::timespec = unsafe { std::mem::zeroed() };
        unsafe { libc::clock_gettime(libc::CLOCK_THREAD_CPUTIME_ID, &mut time) };
        time.tv_sec as u64 * 1_000_000_000 + time.tv_nsec as u64
    }
    #[cfg(not(unix))]
    0
}

pub(crate) fn start() -> Option<Begun> {
    let path = std::env::var_os("MEASURE_LIST_LOG")?;
    LOOKUP_WALL_US.store(0, Ordering::Relaxed);
    LOOKUP_CPU_NS.store(0, Ordering::Relaxed);
    Some(Begun {
        path,
        wall: Instant::now(),
        cpu_ns: thread_cpu_ns(),
    })
}

/// Times one foreground process group lookup.
#[cfg(unix)]
pub(super) fn lookup<T>(read: impl FnOnce() -> T) -> T {
    let (wall, cpu_ns) = (Instant::now(), thread_cpu_ns());
    let value = read();
    LOOKUP_CPU_NS.fetch_add(thread_cpu_ns() - cpu_ns, Ordering::Relaxed);
    LOOKUP_WALL_US.fetch_add(wall.elapsed().as_micros() as u64, Ordering::Relaxed);
    value
}

/// Appends total wall, total CPU, lookup wall, and lookup CPU time in microseconds.
pub(crate) fn finish(begun: Option<Begun>) {
    let Some(begun) = begun else { return };
    let cpu_us = (thread_cpu_ns() - begun.cpu_ns) / 1000;
    let wall_us = begun.wall.elapsed().as_micros();
    let line = format!(
        "{wall_us} {cpu_us} {} {}\n",
        LOOKUP_WALL_US.load(Ordering::Relaxed),
        LOOKUP_CPU_NS.load(Ordering::Relaxed) / 1000
    );
    if let Ok(mut log) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(begun.path)
    {
        let _ = log.write_all(line.as_bytes());
    }
}
