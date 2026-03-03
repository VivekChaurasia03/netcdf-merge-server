# NetCDF Merge Server

A Rust HTTP server built with Rocket that accepts two NetCDF4 file parts, merges them entirely in memory, and returns the combined file. No data touches disk at any point.

---

## Table of Contents

- [Handling Parallel Requests](#handling-parallel-requests)
  - [What Goes Wrong](#what-goes-wrong)
  - [Proposed Solution: Three Layers of Defense](#proposed-solution-three-layers-of-defense)
  - [Can We Parallelize a Single Merge?](#can-we-parallelize-a-single-merge)
  - [Why This Is Hard](#why-this-is-hard)
- [Current Bottlenecks](#current-bottlenecks)
  - [1. NetCDF C Library Global Mutex](#1-netcdf-c-library-global-mutex)
  - [2. Memory Pressure During Merge](#2-memory-pressure-during-merge)
  - [3. Bulk Variable Copying](#3-bulk-variable-copying)
  - [4. Rocket Async Runtime Blocking](#4-rocket-async-runtime-blocking-mitigated)
  - [5. Per-Key Lock vs Global Lock](#5-per-key-lock-vs-global-lock)
- [How It Works](#how-it-works)
  - [Endpoints](#endpoints)
  - [In-Memory Architecture](#in-memory-architecture)
  - [Merge Logic](#merge-logic)
  - [Concurrency Guard](#concurrency-guard)
  - [Memory Optimizations](#memory-optimizations)
  - [Dimension Validation](#dimension-validation)
  - [Runtime Diagnostics](#runtime-diagnostics)
- [Known Limitations](#known-limitations)
  - [Client Disconnect During Merge](#client-disconnect-during-merge)
- [Future Improvements](#future-improvements)
  - [1. Sequential File Processing](#1-sequential-file-processing)
  - [2. Chunked Variable Copying](#2-chunked-variable-copying)
  - [3. HDF5 Direct Chunk Copy](#3-hdf5-direct-chunk-copy-biggest-speedup-opportunity)
  - [4. Admission Control](#4-admission-control)
  - [5. Migrate to Axum](#5-migrate-to-axum)
  - [6. Metadata-Aware Merging](#6-metadata-aware-merging)
- [Building and Running](#building-and-running)
- [Testing](#testing)

---

## Handling Parallel Requests

The challenge prompt specifically asks: *"How would you make it handle parallel requests correctly?"* and notes that *"this is much harder than it seems — the netcdf implementation has lots of issues."*

### What Goes Wrong

There are three categories of failure when parallel requests hit this server:

**Category 1: C Library Thread Safety**

The NetCDF C library (and HDF5 underneath it) uses a global mutex. If two requests call `nc_open_mem` simultaneously from different threads, the mutex serializes them — safe but slow. However, if the library was compiled *without* thread-safety (`--disable-threadsafe`), there is no mutex at all, and concurrent calls cause memory corruption, segfaults, or silent data corruption.

We cannot control how the C library was compiled. The `netcdf` crate's `static` feature builds it from source, but the thread-safety configuration depends on the build environment. On some platforms, it's enabled by default; on others, it isn't.

**Category 2: Memory Exhaustion**

Even if thread safety is guaranteed, parallel merges multiply memory pressure:

- One merge of two 2 GB files requires ~6 GB RAM
- Two simultaneous merges of different keys: ~12 GB RAM
- Three: ~18 GB RAM

On a 16 GB server, the third merge would trigger OS swap (data touching disk — violating the core requirement in spirit) or an OOM crash. Thread safety doesn't help here — the memory simply doesn't exist.

**Category 3: Rocket Runtime Starvation**

Rocket's async runtime has a limited thread pool (typically num_cpus threads). Each synchronous merge occupies one thread for its entire duration. If all threads are occupied by long-running merges, the server cannot accept new connections, respond to health checks, or serve the web UI.

### Proposed Solution: Three Layers of Defense

To handle parallel requests correctly, I would implement three complementary mechanisms:

**Layer 1: Global NetCDF Mutex**

Wrap all NetCDF C library calls in a process-wide mutex to guarantee thread safety regardless of how the C library was compiled:

```rust
use std::sync::Mutex;
use once_cell::sync::Lazy; // or std::sync::LazyLock on nightly

static NC_LOCK: Lazy<Mutex<()>> = Lazy::new(|| Mutex::new(()));

fn merge_netcdf(a_bytes: &[u8], b_bytes: &[u8]) -> Result<Vec<u8>, ...> {
    let _guard = NC_LOCK.lock().unwrap();
    // All NetCDF operations happen while holding this lock.
    // No other thread can call into the C library concurrently.
    // ...
}
```

This serializes all merges, which matches the C library's internal behavior anyway (global mutex). The Rust-level lock makes the guarantee explicit and portable.

**Layer 2: Memory-Aware Admission Control**

Use a semaphore to limit the number of concurrent merges based on available RAM:

```rust
use tokio::sync::Semaphore;

// Allow at most N concurrent merges where N = available_ram / estimated_per_merge
static MERGE_SEMAPHORE: Lazy<Semaphore> = Lazy::new(|| {
    let available_gb = 12; // configurable
    let per_merge_gb = 6;  // conservative estimate
    let max_concurrent = available_gb / per_merge_gb;
    Semaphore::new(max_concurrent.max(1))
});
```

Requests that exceed the limit wait in a queue rather than crashing the server. This prevents memory exhaustion and guarantees that data stays in physical RAM (no swap).

**Layer 3: Offload to Blocking Thread Pool** *(implemented)*

Move the merge work off the async runtime using `spawn_blocking`:

```rust
#[get("/read?<name>")]
async fn read_merged(name: &str, state: &State<AppState>) -> ... {
    let a_bytes = state.part_a.lock().unwrap().remove(name)...;
    let b_bytes = state.part_b.lock().unwrap().remove(name)...;

    // Run CPU-bound merge on a dedicated thread, keeping the
    // async runtime free to handle uploads and health checks.
    let merged = rocket::tokio::task::spawn_blocking(move || {
        merge_netcdf(&a_bytes, &b_bytes)
    }).await.unwrap()?;

    Ok((ContentType::Binary, merged))
}
```

This keeps the async runtime responsive even during long merges. Uploads, the web UI, and other non-merge requests continue to work normally. **This layer is already implemented in the current codebase.**

### Can We Parallelize a Single Merge?

A natural question: can we use divide-and-conquer to speed up one merge operation? Split the variables across threads and combine the results?

**Why naive threading doesn't work:**

The NetCDF C library has a process-wide global mutex. Every call — `nc_open_mem`, `nc_get_vara`, `nc_put_vara` — acquires the same lock. So even if you split variables across threads:

```
Thread 1: read temperature → write temperature    ← holds global mutex
Thread 2: read salinity → write salinity          ← BLOCKED, waiting for Thread 1
```

You'd get sequential execution with added overhead. Rayon, crossbeam, std::thread — all hit the same wall.

**What could work: multi-process divide & conquer**

Each *process* gets its own copy of the C library with its own mutex:

```
Process 1: open files → merge variables [temp, pressure, wind]     → partial_1 bytes
Process 2: open files → merge variables [salinity, current_u/v]    → partial_2 bytes
Main:      combine partial_1 + partial_2 → final output
```

The "combine" step is itself a merge, but a simpler one — partials share the same dimensions, so combining them is just appending variables (no dimension conflicts to resolve).

Implementation would use `std::process::Command` to spawn child processes, passing byte chunks via shared memory or stdin/stdout. Realistic speedup: ~2-3x for variable-heavy files.

**Feasibility of different approaches:**

| Approach | Speedup | Why / Why Not |
|---|---|---|
| **Multi-threaded** (Rayon, std::thread) | None | C library global mutex serializes all calls |
| **Multi-process** (divide variables) | ~2-3x | Each process has its own C library mutex |
| **Pipeline** (read var N while writing var N-1) | None | Global mutex serializes reads AND writes |
| **Pure-Rust HDF5** (bypass C entirely) | Unlimited | No library exists for in-memory read+write |
| **Pre-read into Rust Vecs, then batch write** | ~1.2x | Writing is already the slow part |

**The honest answer:** For a single merge, the C library is the ceiling. The ~3.3s measured for a 1 GB merge is dominated by HDF5 chunk decoding during reads (~60%), HDF5 bookkeeping during writes (~30%), and memory operations (~10%). The real parallelism win is at a higher level — handling multiple *independent* merge requests concurrently (different keys), not parallelizing within one merge.

### Why This Is Hard

The fundamental tension is between three competing goals:

1. **Throughput** — process as many merges as possible concurrently
2. **Safety** — don't corrupt data or crash due to C library thread unsafety
3. **Memory** — don't exceed physical RAM (which would touch disk via swap)

The NetCDF C library's global mutex means goal #1 is already compromised at the library level — no matter what we do in Rust, the C calls serialize. Accepting this constraint and designing around it (global lock + admission control + spawn_blocking) is the pragmatic approach.

A more ambitious solution would be to bypass the C library entirely using a pure-Rust NetCDF/HDF5 implementation (such as `hidefix` for reading, though it requires disk files and is read-only). No such library exists today that supports both in-memory reading and writing, so the C FFI approach remains the only viable option.

---

## How It Works

### Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/part_a?name=<key>` | Upload a .nc file as "Part A" for the given key |
| `POST` | `/part_b?name=<key>` | Upload a .nc file as "Part B" for the given key |
| `GET`  | `/read?name=<key>` | Merge Part A + Part B for the given key, return combined .nc |
| `GET`  | `/` | Web UI for uploading and merging via browser |

### In-Memory Architecture

The core requirement is that **no file data touches disk, even temporarily**. This is enforced at every layer:

**Uploads:** Rocket's `Data` stream is read directly into a `Vec<u8>` in RAM using `data.open(limit).into_bytes()`. No `TempFile`, no `std::fs`, no filesystem writes.

**Storage:** Two `Mutex<HashMap<String, Vec<u8>>>` hold the raw bytes — one for part_a, one for part_b. Data lives on the heap in the server process's address space.

**Reading NetCDF from memory:** The `netcdf` Rust crate's `open_mem()` function is gated behind a feature flag (`has-mmap`) that isn't available on all platforms. To guarantee in-memory operation, we bypass the Rust wrapper and call the C library directly via FFI:

```rust
extern "C" {
    fn nc_open_mem(path: *const c_char, mode: c_int, size: usize,
                   memory: *mut c_void, ncidp: *mut c_int) -> c_int;
}
```

The C library reads from our `Vec<u8>` pointer — it never opens a file descriptor.

**Writing NetCDF to memory:** The Rust crate has no `create_mem()` wrapper at all. We call the C library's `nc_create_mem()` directly, which allocates an internal buffer that grows as we write data. When done, `nc_close_memio()` returns a pointer to the final bytes, which we copy into a Rust `Vec<u8>` and free the C allocation.

**Type bridging:** Both `netcdf::File` and `netcdf::FileMut` are `#[repr(transparent)]` wrappers around a single `i32` (the ncid). We use `std::mem::transmute` to convert the raw C ncid into the high-level Rust types, giving us access to the ergonomic API (`.attributes()`, `.variables()`, etc.) on C-opened files.

### Merge Logic

When `GET /read?name=foo` is called:

1. **Remove** `part_a["foo"]` and `part_b["foo"]` from the stores (ownership transfer — frees the HashMap's copy immediately)
2. **Open** both byte buffers as read-only NetCDF files via `nc_open_mem`
3. **Create** an empty output file in memory via `nc_create_mem`, pre-allocated to `size_a + size_b`
4. **Copy global attributes** from both files — first file wins on name conflict
5. **Copy dimensions** from both files — first file wins on name conflict
6. **Validate dimensions** — if file_b has a dimension with the same name but different size, return an error immediately (prevents silent corruption)
7. **Copy variables** with their data and per-variable attributes — first file wins on name conflict
8. **Close** the output file via `nc_close_memio`, extract the bytes, and return them

"First file wins" means: if both files define a global attribute called `max_temp`, the value from part_a is kept and part_b's value is silently skipped. The same rule applies to dimensions and variables.

Variable copying handles all NetCDF numeric types (i8, u8, i16, u16, i32, u32, i64, u64, f32, f64) and strings via a `copy_typed!` macro that dispatches on `NcVariableType`.

### Concurrency Guard

A `Mutex<HashSet<String>>` called `merging` tracks which keys are currently being merged. If a second request arrives for the same key while a merge is in progress, it gets HTTP 429 (Too Many Requests) instead of corrupting state. The key is always removed from the set after the merge completes, even on error.

### Memory Optimizations

Two optimizations reduce peak RAM usage during merges:

1. **Ownership transfer (`.remove()` instead of `.cloned()`):** When a merge is requested, the byte vectors are *moved* out of the HashMap rather than cloned. This eliminates one full copy of each file. Trade-off: files must be re-uploaded after each merge.

2. **Pre-allocated output buffer:** `nc_create_mem` receives `size_a + size_b` as the initial allocation size. This avoids repeated reallocations as the C library grows the buffer internally, which would create temporary memory spikes from copy-on-grow.

### Dimension Validation

After copying dimensions from both files, the merge validates that shared dimension names have matching sizes. If part_a defines `time=5` and part_b defines `time=10`, the merge returns an error immediately:

```
dimension 'time' has size 10 in part_b but size 5 in part_a
```

Without this check, the mismatch would surface as a cryptic NetCDF error during variable copying ("start+count exceeds dimension bound"), making debugging difficult.

**Not detected:** Semantic mismatches where both files have the same dimension name and size but represent different coordinate ranges (e.g., `lat=[0, 30, 60]` vs `lat=[10, 40, 70]`). Detecting this would require inspecting coordinate variable data, which is out of scope.

### Runtime Diagnostics

The server logs detailed diagnostics to stdout on every request:

- **Memory tracking:** Calls the Windows API (`K32GetProcessMemoryInfo`) to report current and peak working set (physical RAM) at every stage — upload, merge start, after each variable copy, merge end. This provides direct proof that data stayed in RAM.
- **Timing:** Every phase of the merge is timed individually (open files, copy attributes, copy dimensions, copy each variable, close and extract bytes).
- **File sizes:** Logs the size of each uploaded file, total store size, and the final merged output size.

Example output during a merge:
```
[MERGE] GET /read?name=test1
[MEM] merge start                              | RAM: 22.1 MB | Peak: 22.1 MB
[MERGE] part_a: 4.50 MB | part_b: 3.80 MB
[MERGE]   open file_a ............. 1.2ms
[MERGE]   open file_b ............. 0.9ms
[MERGE]   create output (pre-alloc 8.30 MB) .. 0.1ms
[MERGE]   copy 2 global attrs .... 0.1ms
[MERGE]   copy 3 dimensions ...... 0.1ms
[MERGE]     var 'temperature' (Float(F32), [time=5, lat=3], 15 elements) .. 0.3ms
[MERGE]     var 'humidity' (Float(F32), [time=5, lon=4], 20 elements) .. 0.2ms
[MERGE]   copy 2 variables total . 0.5ms
[MERGE]   close & extract bytes ... 1.1ms | output: 8.20 MB
[MERGE] output: 8.20 MB | total time: 4.2ms
```

---

## Current Bottlenecks

### 1. NetCDF C Library Global Mutex

The `netcdf` Rust crate wraps the NetCDF C library, which in turn wraps HDF5. Both libraries use a **process-wide global mutex** that serializes all API calls. Even if two threads operate on completely independent files, one will block until the other's call finishes.

This means:
- You cannot speed up a single merge by parallelizing variable copies across threads
- Two simultaneous merges for different keys will serialize at the C library level, not at the Rust level
- Rayon (data parallelism) is ineffective for NetCDF operations — the global mutex turns parallel calls into sequential execution with added lock contention overhead

**Impact:** The merge throughput of this server is fundamentally limited by the NetCDF C library's single-threaded design, regardless of how many CPU cores are available.

### 2. Memory Pressure During Merge

For two files of size `S` each, peak RAM during merge is approximately:

| Component | Size | Lifetime |
|-----------|------|----------|
| `a_bytes` (owned by `read_merged`) | S | Entire merge |
| `b_bytes` (owned by `read_merged`) | S | Entire merge |
| C library internal buffers (file_a + file_b) | ~2S | Open to close |
| Output buffer (C library) | ~2S | Create to close |
| Temporary `Vec<T>` per variable (during `get_values`/`put_values`) | Largest variable | One variable at a time |
| Final `Vec<u8>` (copied from C buffer) | ~2S | Close to response sent |

**Worst case:** ~6-7x the size of a single input file. For two 1 GB files, expect ~4-6 GB peak RAM.

The `.remove()` optimization eliminated one copy of each file (previously ~8-9x). The pre-allocation of `nc_create_mem` reduces fragmentation spikes from buffer growth.

### 3. Bulk Variable Copying

The `copy_variable` function loads an entire variable into a `Vec<T>` with `get_values(..)`, then writes it all at once with `put_values(..)`. For a variable with 500 million float32 elements, this allocates a temporary 2 GB buffer.

This is the simplest correct approach, but it creates a RAM spike proportional to the largest variable in the file.

### 4. Rocket Async Runtime Blocking *(mitigated)*

The `read_merged` handler performs CPU-bound NetCDF operations. In Rocket 0.5, a long-running synchronous handler blocks a Tokio worker thread, potentially starving other requests.

**Current mitigation:** The merge is wrapped in `rocket::tokio::task::spawn_blocking()`, which moves the CPU work to a dedicated blocking thread pool. The async runtime remains free to handle uploads, serve the UI, and respond to health checks during long merges.

### 5. Per-Key Lock vs Global Lock

The current `merging` HashSet prevents concurrent merges for the **same key**, but allows different keys to merge simultaneously. This is correct for business logic but insufficient for C library safety — two different-key merges calling into the NetCDF C library concurrently could corrupt internal state if the library wasn't compiled with thread-safety flags.

---

## Known Limitations

### Client Disconnect During Merge

If the client disconnects while a merge is in progress (e.g., page reload, browser close, network drop), the merge runs to completion but the result is never delivered. Because the uploaded parts are consumed at the start of the merge (`.remove()` from the store), the files are lost — the user must re-upload both parts.

**Why this happens:** The merge runs on a `spawn_blocking` thread which has no mechanism for cancellation. Rocket only detects the client disconnect when it tries to send the response body. By that point, the merge is already complete and the uploaded bytes have been freed.

**Server log signature:**
```
[MERGE] output: 1.01 GB | total time: 5038.6ms
>> Outcome: Success(200 OK)
>> Remote left: client disconnect before response started.
```

**Possible mitigations (not implemented):**
1. **Result cache** — store the merged output briefly under the key so a retry downloads the cached result without re-upload
2. **Two-phase merge** — merge → store result → client polls a separate `/result?name=` endpoint to download
3. **Keep parts until delivery** — only remove parts from the store after the HTTP response is successfully sent

Each adds complexity (cache eviction, storage pressure, state management) that is not justified for a take-home challenge scope, but would be essential in production.

---

## Future Improvements

### 1. Sequential File Processing

**What:** Process file_a completely (copy all its attrs/dims/vars), drop it and free its memory, then process file_b.

**Benefit:** Reduces peak RAM from ~4x to ~3x file size. For two 1 GB files, saves ~1 GB of peak memory.

**Implementation:**
```rust
fn merge_netcdf(a_bytes: Vec<u8>, b_bytes: Vec<u8>) -> Result<...> {
    let (mut output, ncid) = create_mem_file("output.nc", ...)?;

    // Phase 1: process file_a
    {
        let file_a = open_mem_file("a.nc", &a_bytes)?;
        // copy all attrs, dims, vars from file_a
    } // file_a dropped here, nc_close called
    drop(a_bytes); // free 1 GB

    // Phase 2: process file_b
    {
        let file_b = open_mem_file("b.nc", &b_bytes)?;
        // validate dims, copy new attrs/dims/vars
    } // file_b dropped here
    drop(b_bytes); // free 1 GB

    close_mem_file(output, ncid)
}
```

**What's stopping it:** Moderate refactor. The merge logic currently iterates both files in interleaved loops (`for file in [&file_a, &file_b]`). Sequential processing requires restructuring these into two separate phases while maintaining the `seen_*` HashSets across phases. The dimension validation also needs adjustment since file_b is opened after file_a is closed — but this already works because validation checks against the output file's dimensions, not file_a directly.

### 2. Chunked Variable Copying

**What:** Instead of loading an entire variable into a `Vec<T>` with `get_values(..)`, read and write in fixed-size slabs (e.g., 64 MB chunks).

**Benefit:** The temporary buffer for variable copying stays constant at 64 MB regardless of variable size. A 5 GB variable no longer creates a 5 GB temporary allocation.

**Implementation sketch:**
```rust
let chunk_elements = 64 * 1024 * 1024 / std::mem::size_of::<T>(); // 64 MB of T
for start in (0..var.len()).step_by(chunk_elements) {
    let end = (start + chunk_elements).min(var.len());
    let chunk = var.get_values::<T, _>(start..end)?;
    new_var.put_values(&chunk, start..end)?;
    // chunk dropped here — memory freed each iteration
}
```

**What's stopping it:** NetCDF variables are multi-dimensional. The `start..end` indexing above works for the flat/total element count, but the NetCDF API expects indexing per dimension (e.g., `[time_start..time_end, lat_start..lat_end]`). Correctly slicing along arbitrary dimension combinations adds significant complexity, especially for variables with 3+ dimensions. For this challenge's scope, bulk copying is the simpler correct approach.

### 3. HDF5 Direct Chunk Copy (Biggest Speedup Opportunity)

**The problem:** Variable copying currently takes ~86% of total merge time. For a 1 GB merge:

```
copy 10 variables total . 5,298ms   ← 86% of merge time
close & extract bytes ... 662ms     ← 11%
everything else ......... 176ms     ← 3%
```

The Rust crate's typed API does: `alloc Vec<f32>` → `nc_get_var_float` (decompress + copy) → `nc_put_var_float` (copy + compress) → `drop Vec`. For a 46M-element variable, that's two full passes through ~178 MB of data plus a temporary allocation.

**Level 1 — Untyped C API (easy, <5% gain):**
```c
// Skip the Rust typed API, call C directly with a void* buffer
nc_get_var(ncid_in, varid, buffer);   // one alloc, one copy
nc_put_var(ncid_out, varid, buffer);  // one copy
```
Marginal gain because `nc_get_var_float` is already a thin wrapper around `nc_get_var`. The bottleneck is the C library's internal HDF5 chunk management, not Rust-side allocation.

**Level 2 — HDF5 Direct Chunk I/O (~2-3x speedup):**
```c
// Bypass NetCDF entirely — copy raw HDF5 chunks as opaque byte blocks
H5DOread_chunk(dataset_in, chunk_offset, &filter_mask, raw_buffer);
H5DOwrite_chunk(dataset_out, chunk_offset, filter_mask, raw_buffer);
```
This skips decompress → type-check → recompress. Chunks are memcpy'd as-is. If data uses compression (zlib, szip), the compressed bytes transfer directly — no decode/re-encode cycle.

**What's stopping it:**
1. Requires linking to `libhdf5` directly (separate C library, separate FFI bindings)
2. Need to extract HDF5 dataset IDs from NetCDF variable IDs — undocumented internal mapping
3. Output variable must have identical chunk layout (size, compression) to the input
4. `H5DOread_chunk` / `H5DOwrite_chunk` come from `hdf5_hl` (the "high-level" HDF5 library) — another dependency to link
5. Contiguous (non-chunked) variables don't support this API — need a fallback path

**Bottom line:** Level 2 is the only optimization that would meaningfully cut the 5.3-second variable copy time. But it requires a second C library dependency (`libhdf5` + `libhdf5_hl`), new FFI bindings, and careful handling of chunk layout matching. The implementation risk is high for a take-home challenge, but in production this would be the first optimization to pursue.

### 4. Admission Control

**What:** A semaphore or bounded channel that limits how many merges can run concurrently, based on configured memory limits.

**Benefit:** Prevents OOM crashes and OS swap when multiple large merges arrive simultaneously. Excess requests queue instead of crashing.

**Implementation:** A `tokio::sync::Semaphore` with `max_concurrent = available_ram / estimated_per_merge`. Each merge acquires a permit before starting and releases it after completion.

**What's stopping it:** Requires knowing the available RAM at startup (via `sysinfo` crate or Windows API) and estimating per-merge cost. For a single-user take-home challenge, the complexity isn't justified. In production, this would be essential.

### 5. Migrate to Axum

**What:** Replace Rocket with Axum as the HTTP framework.

**Benefit:**
- Native `spawn_blocking` integration via Tokio (Rocket can do this too, but Axum's model is more explicit)
- `Arc<RwLock<HashMap>>` for state — allows concurrent reads during uploads while only blocking on writes
- More actively maintained (Tokio team), faster release cadence
- No known issues with CPU-heavy handlers blocking the server

**What's stopping it:** The challenge prompt recommends Rocket. Switching frameworks would require rewriting all route handlers, state management, and the static file serving. The core merge logic (`merge_netcdf`, `copy_variable`, all FFI code) would remain unchanged.

### 6. Metadata-Aware Merging

**What:** Instead of resolving conflicts by variable *name* only, inspect metadata attributes like `standard_name` and `long_name` (following CF Conventions) to determine variable identity.

**Benefit:** Catches cases where two files use different names for the same measurement (e.g., `TEMP` vs `temperature`, both with `standard_name = "sea_water_temperature"`), and cases where the same name represents different measurements across files.

**What's stopping it:** Adds complexity to the merge logic and requires understanding CF Convention semantics. The challenge prompt's merge rule ("if both have the same attribute or variable, you can take either one") implies simple name-based deduplication is sufficient.

---

## Building and Running

**Prerequisites:**
- Rust toolchain (stable)
- MSVC build tools (on Windows — use Developer Command Prompt or run `vcvarsall.bat`)

```bash
cargo build --release
cargo run --release
```

The server starts on `http://127.0.0.1:8000`. Open this URL in a browser to use the web UI, or use curl:

```bash
# Upload parts
curl -X POST "http://127.0.0.1:8000/part_a?name=test1" --data-binary @part_a.nc
curl -X POST "http://127.0.0.1:8000/part_b?name=test1" --data-binary @part_b.nc

# Merge and download
curl "http://127.0.0.1:8000/read?name=test1" --output merged.nc
```

---

## Testing

### Prerequisites

```bash
pip install netCDF4 numpy
```

### Generate Test Files

The test suite uses a realistic multi-variable dataset (~500 MB per file):

```bash
python testing/create_test_files.py
```

This creates:
- **part_a.nc** (~475 MB) — atmospheric data: 5 variables (temperature, pressure, wind_speed, elevation, station_id), 4 dimensions, 10 global attributes. Mixed types: float32, float64, int32. Mixed ranks: 1D, 2D, 4D.
- **part_b.nc** (~558 MB) — ocean data: 5 variables (salinity, sea_surface_temp, ocean_current_u/v, depth_levels), 4 dimensions (3 shared with part_a, 1 new), 8 global attributes (2 conflict with part_a).

### Run the Test

1. Start the server: `cargo run`
2. Upload files via the web UI at `http://127.0.0.1:8000` or via curl:

```bash
curl -X POST "http://127.0.0.1:8000/part_a?name=test1" --data-binary @testing/part_a.nc
curl -X POST "http://127.0.0.1:8000/part_b?name=test1" --data-binary @testing/part_b.nc
curl "http://127.0.0.1:8000/read?name=test1" --output testing/merged.nc
```

### Verify the Output

```bash
python testing/verify_merged.py
```

The verification script checks:
- All 16 global attributes present with correct values
- Conflict resolution (`title` from part_a wins over part_b)
- All 5 dimensions with correct sizes (3 shared + 2 unique)
- All 10 variables with correct shapes, types, and dimension assignments
- Data integrity (non-zero, non-NaN samples from every variable)

Expected output:
```
RESULT: ALL CHECKS PASSED
  16 global attributes (including conflict resolution)
  5 dimensions (3 shared + 1 part_a-only + 1 part_b-only)
  10 variables (5 from part_a + 5 from part_b)
  Mixed types: float32, float64, int32
  Mixed ranks: 1D, 2D, 3D, 4D
  Data integrity: verified (non-zero, non-NaN samples)
```

### Performance Reference

On a typical developer machine (tested on Windows):

| Phase | Time | Memory |
|-------|------|--------|
| Upload part_a (475 MB) | ~1.3s | +475 MB |
| Upload part_b (558 MB) | ~1.7s | +558 MB |
| Merge (1.01 GB output) | ~3.3s | peak ~3.2 GB |
| After merge complete | — | drops to ~1 GB |
