"""
Python reference merge + comparison against server-merged output.

This script does two things:
  1. Merges part_a.nc + part_b.nc using pure Python (netCDF4 library)
     with the SAME "first file wins" logic as the Rust server.
  2. Compares the Python-merged result against merged.nc (the one
     downloaded from the server) attribute-by-attribute, dim-by-dim,
     variable-by-variable, and value-by-value.

If the comparison passes, the Rust server's merge logic is verified correct.

Usage:
  python merge_and_compare.py
  (expects part_a.nc, part_b.nc, and merged.nc in the same directory)
"""

import netCDF4 as nc
import numpy as np
import os
import sys

_dir = os.path.dirname(os.path.abspath(__file__))


def python_merge(a_path, b_path, out_path):
    """Merge two NetCDF files using the same logic as the Rust server."""
    print("=== Python Reference Merge ===\n")

    a = nc.Dataset(a_path, "r")
    b = nc.Dataset(b_path, "r")
    out = nc.Dataset(out_path, "w", format="NETCDF4")

    # 1. Global attributes — first file wins
    seen_attrs = set()
    for src in [a, b]:
        for attr in src.ncattrs():
            if attr not in seen_attrs:
                seen_attrs.add(attr)
                out.setncattr(attr, src.getncattr(attr))
    print(f"  Copied {len(seen_attrs)} global attributes")

    # 2. Dimensions — first file wins
    seen_dims = set()
    for src in [a, b]:
        for dname, dim in src.dimensions.items():
            if dname not in seen_dims:
                seen_dims.add(dname)
                out.createDimension(dname, None if dim.isunlimited() else len(dim))
    print(f"  Copied {len(seen_dims)} dimensions")

    # 3. Variables (data + attributes) — first file wins
    seen_vars = set()
    for src in [a, b]:
        for vname, var in src.variables.items():
            if vname not in seen_vars:
                seen_vars.add(vname)

                # Determine if string type
                is_str = var.datatype == str or var.dtype == str

                if is_str:
                    new_var = out.createVariable(vname, str, var.dimensions)
                else:
                    new_var = out.createVariable(vname, var.datatype, var.dimensions)

                # Copy variable attributes
                for attr in var.ncattrs():
                    new_var.setncattr(attr, var.getncattr(attr))

                # Copy data
                if is_str:
                    for i in range(var.shape[0]):
                        new_var[i] = var[i]
                elif var.size > 0:
                    new_var[:] = var[:]

    print(f"  Copied {len(seen_vars)} variables")

    a.close()
    b.close()
    out.close()

    size = os.path.getsize(out_path)
    print(f"  Output: {out_path} ({size / 1024 / 1024:.1f} MB)\n")


def compare_files(ref_path, server_path):
    """Compare Python-merged (reference) vs server-merged (Rust) file."""
    print("=== Comparing: Python merge vs Server merge ===\n")

    ref = nc.Dataset(ref_path, "r")
    srv = nc.Dataset(server_path, "r")
    errors = []
    warnings = []

    # --- Global Attributes ---
    ref_attrs = set(ref.ncattrs())
    srv_attrs = set(srv.ncattrs())

    missing_in_srv = ref_attrs - srv_attrs
    extra_in_srv = srv_attrs - ref_attrs

    if missing_in_srv:
        errors.append(f"Attributes missing from server: {missing_in_srv}")
    if extra_in_srv:
        errors.append(f"Extra attributes in server: {extra_in_srv}")

    matched_attrs = 0
    for attr in ref_attrs & srv_attrs:
        ref_val = ref.getncattr(attr)
        srv_val = srv.getncattr(attr)
        if isinstance(ref_val, np.ndarray):
            if not np.array_equal(ref_val, srv_val):
                errors.append(f"Attr '{attr}': values differ")
            else:
                matched_attrs += 1
        elif isinstance(ref_val, float):
            if not np.isclose(ref_val, srv_val, rtol=1e-6):
                errors.append(f"Attr '{attr}': {ref_val} vs {srv_val}")
            else:
                matched_attrs += 1
        else:
            if str(ref_val) != str(srv_val):
                errors.append(f"Attr '{attr}': '{ref_val}' vs '{srv_val}'")
            else:
                matched_attrs += 1

    print(f"  Attributes: {matched_attrs}/{len(ref_attrs)} match", end="")
    if missing_in_srv or extra_in_srv:
        print(f"  (missing: {len(missing_in_srv)}, extra: {len(extra_in_srv)})")
    else:
        print("  [OK]")

    # --- Dimensions ---
    ref_dims = {name: len(dim) for name, dim in ref.dimensions.items()}
    srv_dims = {name: len(dim) for name, dim in srv.dimensions.items()}

    if ref_dims == srv_dims:
        print(f"  Dimensions: {len(ref_dims)}/{len(ref_dims)} match  [OK]")
    else:
        for name in set(ref_dims) | set(srv_dims):
            if name not in srv_dims:
                errors.append(f"Dim '{name}' missing from server")
            elif name not in ref_dims:
                errors.append(f"Dim '{name}' extra in server")
            elif ref_dims[name] != srv_dims[name]:
                errors.append(f"Dim '{name}': size {ref_dims[name]} vs {srv_dims[name]}")
        print(f"  Dimensions: MISMATCH")

    # --- Variables ---
    ref_vars = set(ref.variables.keys())
    srv_vars = set(srv.variables.keys())

    missing_vars = ref_vars - srv_vars
    extra_vars = srv_vars - ref_vars

    if missing_vars:
        errors.append(f"Variables missing from server: {missing_vars}")
    if extra_vars:
        errors.append(f"Extra variables in server: {extra_vars}")

    matched_vars = 0
    for vname in sorted(ref_vars & srv_vars):
        rv = ref.variables[vname]
        sv = srv.variables[vname]

        is_str = rv.datatype == str or rv.dtype == str

        # Check dimensions
        if rv.dimensions != sv.dimensions:
            errors.append(f"Var '{vname}': dims {rv.dimensions} vs {sv.dimensions}")
            continue

        # Check shape
        if rv.shape != sv.shape:
            errors.append(f"Var '{vname}': shape {rv.shape} vs {sv.shape}")
            continue

        # Check variable attributes
        rv_attrs = set(rv.ncattrs())
        sv_attrs = set(sv.ncattrs())
        attr_diff = rv_attrs.symmetric_difference(sv_attrs)
        if attr_diff:
            warnings.append(f"Var '{vname}': attribute difference: {attr_diff}")

        # Check data
        if is_str:
            all_match = True
            for i in range(rv.shape[0]):
                if str(rv[i]) != str(sv[i]):
                    errors.append(f"Var '{vname}' string[{i}]: '{rv[i]}' vs '{sv[i]}'")
                    all_match = False
            if all_match:
                matched_vars += 1
        else:
            ref_data = rv[:]
            srv_data = sv[:]
            if rv.dtype.kind == 'f':  # float
                if np.allclose(ref_data, srv_data, rtol=1e-6, equal_nan=True):
                    matched_vars += 1
                else:
                    diff_count = np.count_nonzero(~np.isclose(ref_data, srv_data, rtol=1e-6, equal_nan=True))
                    errors.append(f"Var '{vname}': {diff_count} values differ (out of {rv.size})")
            else:  # integer
                if np.array_equal(ref_data, srv_data):
                    matched_vars += 1
                else:
                    diff_count = np.count_nonzero(ref_data != srv_data)
                    errors.append(f"Var '{vname}': {diff_count} values differ (out of {rv.size})")

    total_vars = len(ref_vars & srv_vars)
    print(f"  Variables:  {matched_vars}/{total_vars} data-match", end="")
    if missing_vars or extra_vars:
        print(f"  (missing: {len(missing_vars)}, extra: {len(extra_vars)})")
    else:
        print("  [OK]")

    ref.close()
    srv.close()

    # --- Verdict ---
    print()
    if warnings:
        print(f"  Warnings ({len(warnings)}):")
        for w in warnings:
            print(f"    - {w}")
        print()

    print("=" * 60)
    if errors:
        print(f"RESULT: MISMATCH ({len(errors)} errors)")
        for e in errors:
            print(f"  - {e}")
    else:
        print("RESULT: PERFECT MATCH")
        print(f"  {matched_attrs} attributes, {len(ref_dims)} dimensions, {matched_vars} variables")
        print("  All values identical between Python merge and Rust server merge.")
        print("  → Server merge logic is verified correct.")
    print("=" * 60)

    return len(errors) == 0


if __name__ == "__main__":
    a_path = os.path.join(_dir, "part_a.nc")
    b_path = os.path.join(_dir, "part_b.nc")
    ref_path = os.path.join(_dir, "python_merged.nc")
    srv_path = os.path.join(_dir, "merged.nc")

    # Check inputs exist
    for p, label in [(a_path, "part_a.nc"), (b_path, "part_b.nc"), (srv_path, "merged.nc")]:
        if not os.path.exists(p):
            print(f"ERROR: {label} not found at {p}")
            if label == "merged.nc":
                print("  → Upload part_a + part_b via the web UI, merge, and save as merged.nc in testing/")
            sys.exit(1)

    # Step 1: Create reference merge
    python_merge(a_path, b_path, ref_path)

    # Step 2: Compare against server output
    ok = compare_files(ref_path, srv_path)
    sys.exit(0 if ok else 1)
