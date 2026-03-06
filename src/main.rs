#[macro_use]
extern crate rocket;

use netcdf::types::{FloatType, IntType, NcVariableType};
use rocket::data::{Data, ToByteUnit};
use rocket::http::{ContentType, Status};
use rocket::response::status;
use rocket::State;
use std::collections::{HashMap, HashSet};
use std::ffi::{c_char, c_int, c_void, CString};
use std::sync::Mutex;
use std::time::Instant;

type Store = Mutex<HashMap<String, Vec<u8>>>;

struct AppState {
    part_a: Store,
    part_b: Store,
    merging: Mutex<HashSet<String>>,
}

// --- Memory diagnostics (Linux /proc/self/status) ---

/// Returns (current_rss_mb, peak_rss_mb) from /proc/self/status.
/// VmRSS = current resident set size, VmHWM = peak RSS (High Water Mark).
fn get_memory_mb() -> (f64, f64) {
    let Ok(status) = std::fs::read_to_string("/proc/self/status") else {
        return (-1.0, -1.0);
    };
    let mut current_kb: Option<u64> = None;
    let mut peak_kb: Option<u64> = None;
    for line in status.lines() {
        if let Some(rest) = line.strip_prefix("VmRSS:") {
            current_kb = rest.split_whitespace().next().and_then(|v| v.parse().ok());
        } else if let Some(rest) = line.strip_prefix("VmHWM:") {
            peak_kb = rest.split_whitespace().next().and_then(|v| v.parse().ok());
        }
        if current_kb.is_some() && peak_kb.is_some() {
            break;
        }
    }
    match (current_kb, peak_kb) {
        (Some(c), Some(p)) => (c as f64 / 1024.0, p as f64 / 1024.0),
        _ => (-1.0, -1.0),
    }
}

fn format_bytes(b: usize) -> String {
    if b < 1024 {
        format!("{} B", b)
    } else if b < 1024 * 1024 {
        format!("{:.1} KB", b as f64 / 1024.0)
    } else if b < 1024 * 1024 * 1024 {
        format!("{:.2} MB", b as f64 / (1024.0 * 1024.0))
    } else {
        format!("{:.2} GB", b as f64 / (1024.0 * 1024.0 * 1024.0))
    }
}

fn log_mem(label: &str) {
    let (current, peak) = get_memory_mb();
    println!("[MEM] {:<40} | RAM: {:.1} MB | Peak: {:.1} MB", label, current, peak);
}

// --- Error handling helpers ---

/// Build a JSON error response: {"error": "...", "code": "..."}
fn json_error(status: Status, code: &str, message: &str) -> status::Custom<(ContentType, String)> {
    let escaped_msg = message.replace('\\', "\\\\").replace('"', "\\\"").replace('\n', " ");
    let body = format!(
        r#"{{"error":"{}","code":"{}"}}"#,
        escaped_msg, code
    );
    println!("[ERROR] {} {} — {}", status.code, code, message);
    status::Custom(status, (ContentType::JSON, body))
}

/// Validate a merge key name.
fn validate_key(name: &str) -> Result<(), status::Custom<(ContentType, String)>> {
    let trimmed = name.trim();
    if trimmed.is_empty() {
        return Err(json_error(Status::BadRequest, "KEY_EMPTY", "key name cannot be empty"));
    }
    if trimmed.len() > 256 {
        return Err(json_error(Status::BadRequest, "KEY_TOO_LONG", "key name too long (max 256 chars)"));
    }
    Ok(())
}

/// NetCDF4 files start with HDF5 magic: 0x89 0x48 0x44 0x46
/// Classic NetCDF starts with 'CDF' (0x43 0x44 0x46 0x01 or 0x02)
fn is_valid_netcdf_magic(bytes: &[u8]) -> bool {
    if bytes.len() < 4 {
        return false;
    }
    // HDF5 magic (NetCDF4)
    if bytes[0] == 0x89 && bytes[1] == 0x48 && bytes[2] == 0x44 && bytes[3] == 0x46 {
        return true;
    }
    // Classic NetCDF magic
    if bytes[0] == 0x43 && bytes[1] == 0x44 && bytes[2] == 0x46
        && (bytes[3] == 0x01 || bytes[3] == 0x02 || bytes[3] == 0x05)
    {
        return true;
    }
    false
}

// --- FFI for in-memory NetCDF (not exposed by the high-level crate) ---

#[repr(C)]
struct NcMemio {
    size: usize,
    memory: *mut c_void,
    flags: c_int,
}

const NC_NOWRITE: c_int = 0x0000;
const NC_NETCDF4: c_int = 0x1000;
const NC_CLOBBER: c_int = 0x0000;

extern "C" {
    fn nc_open_mem(
        path: *const c_char,
        mode: c_int,
        size: usize,
        memory: *mut c_void,
        ncidp: *mut c_int,
    ) -> c_int;
    fn nc_create_mem(
        path: *const c_char,
        mode: c_int,
        initialsize: usize,
        ncidp: *mut c_int,
    ) -> c_int;
    fn nc_close_memio(ncid: c_int, info: *mut NcMemio) -> c_int;
    fn free(ptr: *mut c_void);
}

/// Open an in-memory buffer as a read-only NetCDF file.
fn open_mem_file(name: &str, bytes: &[u8]) -> Result<netcdf::File, Box<dyn std::error::Error>> {
    let cname = CString::new(name)?;
    let mut ncid: c_int = 0;
    let rc = unsafe {
        nc_open_mem(
            cname.as_ptr(),
            NC_NOWRITE,
            bytes.len(),
            bytes.as_ptr() as *mut c_void,
            &mut ncid,
        )
    };
    if rc != 0 {
        return Err(format!("nc_open_mem failed (rc={})", rc).into());
    }
    // File is #[repr(transparent)] all the way down to a single i32 ncid
    Ok(unsafe { std::mem::transmute::<c_int, netcdf::File>(ncid) })
}

/// Create an in-memory NetCDF4 file for writing.
/// Returns the FileMut and the raw ncid (needed for close_mem_file later).
fn create_mem_file(name: &str, initial_size: usize) -> Result<(netcdf::FileMut, c_int), Box<dyn std::error::Error>> {
    let cname = CString::new(name)?;
    let mut ncid: c_int = 0;
    let rc = unsafe { nc_create_mem(cname.as_ptr(), NC_NETCDF4 | NC_CLOBBER, initial_size, &mut ncid) };
    if rc != 0 {
        return Err(format!("nc_create_mem failed (rc={})", rc).into());
    }
    Ok(unsafe { (std::mem::transmute::<c_int, netcdf::FileMut>(ncid), ncid) })
}

/// Close an in-memory writable file and return its bytes.
fn close_mem_file(
    file: netcdf::FileMut,
    ncid: c_int,
) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    std::mem::forget(file); // prevent Drop from calling nc_close

    let mut memio = NcMemio {
        size: 0,
        memory: std::ptr::null_mut(),
        flags: 0,
    };
    let rc = unsafe { nc_close_memio(ncid, &mut memio) };
    if rc != 0 {
        return Err(format!("nc_close_memio failed (rc={})", rc).into());
    }

    let bytes = if memio.memory.is_null() || memio.size == 0 {
        Vec::new()
    } else {
        unsafe { std::slice::from_raw_parts(memio.memory as *const u8, memio.size) }.to_vec()
    };

    if !memio.memory.is_null() {
        unsafe { free(memio.memory) };
    }
    Ok(bytes)
}

// --- Routes ---

#[post("/part_a?<name>", data = "<data>")]
async fn upload_part_a(
    name: &str,
    data: Data<'_>,
    state: &State<AppState>,
) -> Result<&'static str, status::Custom<(ContentType, String)>> {
    let t0 = Instant::now();
    println!("\n[UPLOAD] POST /part_a?name={}", name);
    log_mem("before reading request body");

    validate_key(name)?;

    let bytes = data
        .open(2.gibibytes())
        .into_bytes()
        .await
        .map_err(|e| json_error(Status::InternalServerError, "READ_FAILED", &e.to_string()))?;

    if bytes.is_empty() {
        return Err(json_error(Status::BadRequest, "EMPTY_BODY", "request body is empty — no file data received"));
    }

    if !is_valid_netcdf_magic(&bytes) {
        return Err(json_error(
            Status::BadRequest,
            "INVALID_FILE",
            &format!("not a valid NetCDF file (bad magic bytes: {:02x} {:02x} {:02x} {:02x})",
                     bytes[0], bytes[1], bytes.get(2).copied().unwrap_or(0), bytes.get(3).copied().unwrap_or(0))
        ));
    };

    let size = bytes.len();
    println!("[UPLOAD] received {} from client", format_bytes(size));

    state
        .part_a
        .lock()
        .unwrap()
        .insert(name.to_string(), bytes.into_inner());

    let total_stored: usize = state.part_a.lock().unwrap().values().map(|v| v.len()).sum();
    println!("[UPLOAD] part_a['{}'] stored | total part_a store: {}", name, format_bytes(total_stored));
    log_mem("after storing part_a");
    println!("[UPLOAD] completed in {:.1}ms", t0.elapsed().as_secs_f64() * 1000.0);

    Ok("stored part_a")
}

#[post("/part_b?<name>", data = "<data>")]
async fn upload_part_b(
    name: &str,
    data: Data<'_>,
    state: &State<AppState>,
) -> Result<&'static str, status::Custom<(ContentType, String)>> {
    let t0 = Instant::now();
    println!("\n[UPLOAD] POST /part_b?name={}", name);
    log_mem("before reading request body");

    validate_key(name)?;

    let bytes = data
        .open(2.gibibytes())
        .into_bytes()
        .await
        .map_err(|e| json_error(Status::InternalServerError, "READ_FAILED", &e.to_string()))?;

    if bytes.is_empty() {
        return Err(json_error(Status::BadRequest, "EMPTY_BODY", "request body is empty — no file data received"));
    }

    if !is_valid_netcdf_magic(&bytes) {
        return Err(json_error(
            Status::BadRequest,
            "INVALID_FILE",
            &format!("not a valid NetCDF file (bad magic bytes: {:02x} {:02x} {:02x} {:02x})",
                     bytes[0], bytes[1], bytes.get(2).copied().unwrap_or(0), bytes.get(3).copied().unwrap_or(0))
        ));
    };

    let size = bytes.len();
    println!("[UPLOAD] received {} from client", format_bytes(size));

    state
        .part_b
        .lock()
        .unwrap()
        .insert(name.to_string(), bytes.into_inner());

    let total_stored: usize = state.part_b.lock().unwrap().values().map(|v| v.len()).sum();
    println!("[UPLOAD] part_b['{}'] stored | total part_b store: {}", name, format_bytes(total_stored));
    log_mem("after storing part_b");
    println!("[UPLOAD] completed in {:.1}ms", t0.elapsed().as_secs_f64() * 1000.0);

    Ok("stored part_b")
}

#[get("/read?<name>")]
async fn read_merged(
    name: &str,
    state: &State<AppState>,
) -> Result<(ContentType, Vec<u8>), status::Custom<(ContentType, String)>> {
    let t0 = Instant::now();
    let key = name.to_string();
    println!("\n[MERGE] GET /read?name={}", name);
    log_mem("merge start");

    validate_key(name)?;

    // Prevent concurrent merges for the same key
    {
        let mut merging = state.merging.lock().unwrap();
        if !merging.insert(key.clone()) {
            return Err(json_error(
                Status::TooManyRequests,
                "MERGE_IN_PROGRESS",
                &format!("merge already in progress for '{}'", name),
            ));
        }
    }

    // Extract bytes from stores (removes them to free memory after merge)
    let a_bytes = match state.part_a.lock().unwrap().remove(name) {
        Some(b) => b,
        None => {
            state.merging.lock().unwrap().remove(&key);
            return Err(json_error(
                Status::NotFound,
                "NOT_FOUND",
                &format!("part_a not found for '{}' — upload it first", name),
            ));
        }
    };
    let b_bytes = match state.part_b.lock().unwrap().remove(name) {
        Some(b) => b,
        None => {
            // Restore part_a since we already removed it
            state.part_a.lock().unwrap().insert(key.clone(), a_bytes);
            state.merging.lock().unwrap().remove(&key);
            return Err(json_error(
                Status::NotFound,
                "NOT_FOUND",
                &format!("part_b not found for '{}' — upload it first", name),
            ));
        }
    };

    println!(
        "[MERGE] part_a: {} | part_b: {}",
        format_bytes(a_bytes.len()),
        format_bytes(b_bytes.len())
    );
    log_mem("after removing parts from store");

    // Run CPU-heavy merge on a blocking thread to avoid starving the async runtime.
    let merge_result = rocket::tokio::task::spawn_blocking(move || {
        merge_netcdf(a_bytes, b_bytes).map_err(|e| e.to_string())
    })
    .await;

    // Always release the merge lock
    state.merging.lock().unwrap().remove(&key);

    let merged = merge_result
        .map_err(|e| {
            println!(
                "[MERGE] FAILED for '{}' in {:.1}ms (join error)",
                key,
                t0.elapsed().as_secs_f64() * 1000.0
            );
            json_error(
                Status::InternalServerError,
                "MERGE_FAILED",
                &format!("merge task panicked: {}", e),
            )
        })?
        .map_err(|e| {
            println!(
                "[MERGE] FAILED for '{}' in {:.1}ms",
                key,
                t0.elapsed().as_secs_f64() * 1000.0
            );
            // Classify: dimension mismatch is a user input error (422), not a server error
            if e.contains("dimension '") && e.contains("has size") {
                json_error(Status::UnprocessableEntity, "DIMENSION_MISMATCH", &e)
            } else {
                json_error(Status::InternalServerError, "MERGE_FAILED", &e)
            }
        })?;

    println!(
        "[MERGE] output: {} | total time: {:.1}ms",
        format_bytes(merged.len()),
        t0.elapsed().as_secs_f64() * 1000.0
    );
    log_mem("after merge complete");

    Ok((ContentType::Binary, merged))
}

// --- Merge logic ---

fn merge_netcdf(a_bytes: Vec<u8>, b_bytes: Vec<u8>) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let estimated = a_bytes.len() + b_bytes.len();
    let step = Instant::now();
    // Safety: if an error occurs below, `output` (FileMut) drops normally,
    // calling nc_close() which frees the C library's internal memory — no leak.
    // forget() is only called on the success path inside close_mem_file().
    let (mut output, ncid) = create_mem_file("output.nc", estimated)?;
    println!("[MERGE]   create output (pre-alloc {}) .. {:.1}ms", format_bytes(estimated), step.elapsed().as_secs_f64() * 1000.0);

    let mut seen_attrs: HashSet<String> = HashSet::new();
    let mut seen_dims: HashSet<String> = HashSet::new();
    let mut seen_vars: HashSet<String> = HashSet::new();
    let mut var_count = 0;

    // --- Phase 1: process file_a entirely, then free its memory ---
    let step = Instant::now();
    let file_a = open_mem_file("a.nc", &a_bytes)?;
    println!("[MERGE]   open file_a ............. {:.1}ms", step.elapsed().as_secs_f64() * 1000.0);

    for attr in file_a.attributes() {
        let aname = attr.name().to_string();
        if seen_attrs.insert(aname.clone()) {
            output.add_attribute(&aname, attr.value()?)?;
        }
    }
    for dim in file_a.dimensions() {
        let dname = dim.name();
        if seen_dims.insert(dname.clone()) {
            if dim.is_unlimited() {
                output.add_unlimited_dimension(&dname)?;
            } else {
                output.add_dimension(&dname, dim.len())?;
            }
        }
    }
    let step = Instant::now();
    for var in file_a.variables() {
        let vname = var.name();
        if seen_vars.insert(vname.clone()) {
            let vt = Instant::now();
            let var_len = var.len();
            let var_type = format!("{:?}", var.vartype());
            let dims: Vec<String> = var.dimensions().iter().map(|d| format!("{}={}", d.name(), d.len())).collect();
            copy_variable(&var, &mut output)?;
            var_count += 1;
            println!("[MERGE]     var '{}' ({}, [{}], {} elements) .. {:.1}ms",
                vname, var_type, dims.join(", "), var_len, vt.elapsed().as_secs_f64() * 1000.0);
            log_mem(&format!("after copying var '{}'", vname));
        }
    }
    println!("[MERGE]   copy a: {} attrs/dims, {} vars .. {:.1}ms", seen_attrs.len(), var_count, step.elapsed().as_secs_f64() * 1000.0);
    drop(file_a);   // release borrow so a_bytes can be freed
    drop(a_bytes);  // free ~1 GB
    log_mem("after freeing file_a");

    // --- Phase 2: process file_b entirely, then free its memory ---
    let step = Instant::now();
    let file_b = open_mem_file("b.nc", &b_bytes)?;
    println!("[MERGE]   open file_b ............. {:.1}ms", step.elapsed().as_secs_f64() * 1000.0);

    for attr in file_b.attributes() {
        let aname = attr.name().to_string();
        if seen_attrs.insert(aname.clone()) {
            output.add_attribute(&aname, attr.value()?)?;
        }
    }
    for dim in file_b.dimensions() {
        let dname = dim.name();
        if seen_dims.contains(&dname) {
            // Validate matching size — detect conflicts early
            if let Some(existing) = output.dimension(&dname) {
                if existing.len() != dim.len() {
                    return Err(format!(
                        "dimension '{}' has size {} in part_b but size {} in part_a",
                        dname, dim.len(), existing.len()
                    ).into());
                }
            }
        } else {
            seen_dims.insert(dname.clone());
            if dim.is_unlimited() {
                output.add_unlimited_dimension(&dname)?;
            } else {
                output.add_dimension(&dname, dim.len())?;
            }
        }
    }
    let b_var_start = var_count;
    let step = Instant::now();
    for var in file_b.variables() {
        let vname = var.name();
        if seen_vars.insert(vname.clone()) {
            let vt = Instant::now();
            let var_len = var.len();
            let var_type = format!("{:?}", var.vartype());
            let dims: Vec<String> = var.dimensions().iter().map(|d| format!("{}={}", d.name(), d.len())).collect();
            copy_variable(&var, &mut output)?;
            var_count += 1;
            println!("[MERGE]     var '{}' ({}, [{}], {} elements) .. {:.1}ms",
                vname, var_type, dims.join(", "), var_len, vt.elapsed().as_secs_f64() * 1000.0);
            log_mem(&format!("after copying var '{}'", vname));
        }
    }
    println!("[MERGE]   copy b: {} new vars .. {:.1}ms", var_count - b_var_start, step.elapsed().as_secs_f64() * 1000.0);
    drop(file_b);   // release borrow so b_bytes can be freed
    drop(b_bytes);  // free ~1 GB
    log_mem("after freeing file_b");

    println!("[MERGE]   {} variables total", var_count);

    // --- Phase 3: close — inputs already freed, only HDF5 buffer + output buffer in RAM ---
    let step = Instant::now();
    let result = close_mem_file(output, ncid)?;
    println!("[MERGE]   close & extract bytes ... {:.1}ms | output: {}", step.elapsed().as_secs_f64() * 1000.0, format_bytes(result.len()));
    log_mem("after close_mem_file");

    Ok(result)
}

fn copy_variable(
    var: &netcdf::Variable,
    output: &mut netcdf::FileMut,
) -> Result<(), Box<dyn std::error::Error>> {
    let name = var.name();
    let dim_names: Vec<String> = var.dimensions().iter().map(|d| d.name()).collect();
    let dim_refs: Vec<&str> = dim_names.iter().map(|s| s.as_str()).collect();

    macro_rules! copy_typed {
        ($ty:ty) => {{
            let mut new_var = output.add_variable::<$ty>(&name, &dim_refs)?;
            for attr in var.attributes() {
                let val = attr.value()?;
                new_var.put_attribute(attr.name(), val)?;
            }
            if var.len() > 0 {
                let data = var.get_values::<$ty, _>(..)?;
                new_var.put_values(&data, ..)?;
            }
        }};
    }

    match var.vartype() {
        NcVariableType::Int(IntType::I8) => copy_typed!(i8),
        NcVariableType::Int(IntType::U8) => copy_typed!(u8),
        NcVariableType::Int(IntType::I16) => copy_typed!(i16),
        NcVariableType::Int(IntType::U16) => copy_typed!(u16),
        NcVariableType::Int(IntType::I32) => copy_typed!(i32),
        NcVariableType::Int(IntType::U32) => copy_typed!(u32),
        NcVariableType::Int(IntType::I64) => copy_typed!(i64),
        NcVariableType::Int(IntType::U64) => copy_typed!(u64),
        NcVariableType::Float(FloatType::F32) => copy_typed!(f32),
        NcVariableType::Float(FloatType::F64) => copy_typed!(f64),
        NcVariableType::String => {
            let mut new_var = output.add_string_variable(&name, &dim_refs)?;
            for attr in var.attributes() {
                let val = attr.value()?;
                new_var.put_attribute(attr.name(), val)?;
            }
            if var.len() > 0 {
                for i in 0..var.len() {
                    let s = var.get_string(i)?;
                    new_var.put_string(&s, i)?;
                }
            }
        }
        other => {
            return Err(format!("unsupported variable type {:?} for '{}'", other, name).into());
        }
    }

    Ok(())
}

use rocket::fs::{FileServer, NamedFile};
use std::path::Path;

#[get("/")]
async fn index() -> Option<NamedFile> {
    NamedFile::open(Path::new("static/index.html")).await.ok()
}

#[launch]
fn rocket() -> _ {
    println!("=========================================");
    println!(" NetCDF Merge Server — Diagnostics ON");
    println!("=========================================");
    log_mem("server startup");
    println!();

    rocket::build()
        .manage(AppState {
            part_a: Mutex::new(HashMap::new()),
            part_b: Mutex::new(HashMap::new()),
            merging: Mutex::new(HashSet::new()),
        })
        .mount("/", routes![index, upload_part_a, upload_part_b, read_merged])
        .mount("/", FileServer::from("static"))
}
