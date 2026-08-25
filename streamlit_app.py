"""
DG Declaration Builder — Streamlit app
========================================
Web UI wrapper around dg_declaration_builder.py's core logic (column
matching, MSDS/UN-cert verification, grouping, and template-based DGDI
generation). Run locally with:

    streamlit run streamlit_app.py

or deploy on Streamlit Community Cloud — see the accompanying notes.
"""

import io
import json
import zipfile
from datetime import date

import streamlit as st

from dg_declaration_builder import (
    REQUIRED_FIELDS,
    CHECKPOINTS,
    SHIPMENT_FIELDS,
    parse_annexure,
    extract_pdf_text,
    extract_cert_info,
    run_verification,
    compute_groups,
    build_dgd_workbook,
)

st.set_page_config(page_title="DG Declaration Builder", page_icon="\U0001F6A2", layout="wide")

SHIPMENT_FIELD_LABELS = [
    ("shipperBlock", "Shipper", "textarea"),
    ("consigneeBlock", "Consignee", "textarea"),
    ("referenceNumbers", "Reference Number(s)", "text"),
    ("emergencyContact", "24hr emergency contact", "text"),
    ("carrier", "Carrier", "text"),
    ("bookingNumber", "Carrier's booking number", "text"),
    ("shipNameVoyage", "Ship's name & voyage no.", "text"),
    ("containerNumbers", "Container number(s)", "text"),
    ("portOfLoading", "Port of loading", "text"),
    ("portOfUnloading", "Port of unloading", "text"),
    ("finalPlaceDelivery", "Final place of delivery", "text"),
    ("placeDate", "Place and date", "text"),
    ("signatoryCompany", "Signatory company/org", "text"),
    ("packerSignatory", "Signature on behalf of packer", "text"),
    ("shipperSignatory", "Signature on behalf of shipper", "text"),
]

# ----------------------------------------------------------------------
# Session state defaults
# ----------------------------------------------------------------------
for k in SHIPMENT_FIELDS:
    st.session_state.setdefault(k, "")
st.session_state.setdefault("shipment_loaded_marker", None)
st.session_state.setdefault("rows", None)
st.session_state.setdefault("verification", None)
st.session_state.setdefault("template_bytes", None)
st.session_state.setdefault("groups", None)
st.session_state.setdefault("threshold", 23.0)

st.title("\U0001F6A2 DG Declaration Builder")
st.caption("Annexure \u2192 verified \u2192 IMO Dangerous Goods Declaration (DGDI)")

# ----------------------------------------------------------------------
# STEP 1 — Upload
# ----------------------------------------------------------------------
st.header("1. Upload source documents")
c1, c2, c3, c4 = st.columns(4)
with c1:
    annexure_file = st.file_uploader("Annexure (required)", type=["xlsx", "xls"])
with c2:
    template_file = st.file_uploader("DGDI Template (required)", type=["xlsx"])
with c3:
    msds_files = st.file_uploader("MSDS PDFs (optional)", type=["pdf"], accept_multiple_files=True)
with c4:
    cert_files = st.file_uploader("UN Certificate PDFs (optional)", type=["pdf"], accept_multiple_files=True)

process_disabled = not (annexure_file and template_file)
if st.button("Process files", type="primary", disabled=process_disabled):
    with st.spinner("Reading annexure..."):
        rows, sheet_name, col_map, score = parse_annexure(annexure_file)
    if not rows:
        st.error("No usable rows found \u2014 check the annexure has the required columns.")
    else:
        st.session_state.rows = rows
        st.session_state.sheet_name = sheet_name
        st.session_state.score = score

        msds_docs = []
        for f in (msds_files or []):
            with st.spinner(f"Reading {f.name}..."):
                msds_docs.append({"name": f.name, "text": extract_pdf_text(f)})

        cert_docs = []
        for f in (cert_files or []):
            with st.spinner(f"Reading {f.name}..."):
                text = extract_pdf_text(f)
                info = extract_cert_info(text)
                cert_docs.append({"name": f.name, "text": text, "info": info})

        st.session_state.template_bytes = template_file.getvalue()
        st.session_state.verification = run_verification(rows, msds_docs, cert_docs, date.today())
        st.session_state.groups = None  # force re-generation after a fresh process
        st.rerun()

if process_disabled:
    st.info("Upload at least the Annexure and the DGDI template to continue.")

# ----------------------------------------------------------------------
# STEP 2 — Verification
# ----------------------------------------------------------------------
if st.session_state.rows:
    st.success(
        f"Parsed {len(st.session_state.rows)} rows from sheet "
        f"'{st.session_state.sheet_name}' "
        f"({st.session_state.score}/{len(REQUIRED_FIELDS)} required columns matched)."
    )

    st.header("2. Verification results")
    counts = {"OK": 0, "WARNING": 0, "ERROR": 0}
    for v in st.session_state.verification:
        counts[v["status"]] += 1
    st.write(f"\u2705 {counts['OK']} OK \u00b7 \u26a0\ufe0f {counts['WARNING']} warning \u00b7 \u274c {counts['ERROR']} error")

    icon = {"OK": "\u2705", "WARNING": "\u26a0\ufe0f", "ERROR": "\u274c"}
    for v in st.session_state.verification:
        row = v["row"]
        title = f"{icon[v['status']]} {row['materialDescription']} \u2014 UN {row['unNumber']}"
        with st.expander(title):
            st.write(f"**MSDS:** {v['msds_match']['name'] if v['msds_match'] else '_not uploaded_'}")
            st.write(f"**UN Cert:** {v['cert_match']['name'] if v['cert_match'] else '_not uploaded_'}")
            for c in v["msds_checks"]:
                mark = "\u2705" if c["ok"] else "\u274c"
                st.write(f"{mark} MSDS \u2014 {c['field']}: expected `{c['expected']}`")
            for c in v["cert_checks"]:
                mark = "\u2705" if c["ok"] else "\u274c"
                found = f", found `{c['found']}`" if c.get("found") else ""
                st.write(f"{mark} Cert \u2014 {c['field']}: expected `{c['expected']}`{found}")
            if not v["msds_checks"] and not v["cert_checks"]:
                st.caption("No source documents matched to this row \u2014 declaration will use the annexure data as-is.")

    st.caption(
        "You can proceed even if flags are raised. Declarations are generated from the "
        "annexure data \u2014 flags are for your review, not blockers."
    )

    # ----------------------------------------------------------------------
    # STEP 3 — Rules + shipment details
    # ----------------------------------------------------------------------
    st.header("3. Grouping rules & shipment details")

    with st.expander("Active grouping sequence", expanded=False):
        for i, (label, cond) in enumerate(CHECKPOINTS, 1):
            st.write(f"**{i}. {label}** \u2014 {cond}")

    st.session_state.threshold = st.number_input(
        "Flash point threshold (\u00b0C)", value=st.session_state.threshold, step=0.5
    )

    st.subheader("Shipment & document details")
    st.caption(
        "Vessel, voyage, booking and signatory details are usually only known after "
        "booking \u2014 leave blank and fill in later, or complete now."
    )

    load_col, save_col = st.columns(2)
    with load_col:
        shipment_json_file = st.file_uploader("Load a saved shipment.json", type=["json"], key="shipment_json_upload")
        if shipment_json_file is not None:
            marker = (shipment_json_file.name, shipment_json_file.size)
            if marker != st.session_state.shipment_loaded_marker:
                data = json.load(shipment_json_file)
                for k in SHIPMENT_FIELDS:
                    st.session_state[k] = data.get(k, "")
                st.session_state.shipment_loaded_marker = marker
                st.rerun()
    with save_col:
        current_shipment = {k: st.session_state.get(k, "") for k in SHIPMENT_FIELDS}
        st.download_button(
            "Save current shipment details as JSON",
            data=json.dumps(current_shipment, indent=2),
            file_name="shipment.json",
            mime="application/json",
        )

    left, right = st.columns(2)
    for idx, (key, label, widget) in enumerate(SHIPMENT_FIELD_LABELS):
        target = left if idx % 2 == 0 else right
        with target:
            if widget == "textarea":
                st.text_area(label, key=key, height=100)
            else:
                st.text_input(label, key=key)

    if st.button("Generate declarations", type="primary"):
        st.session_state.groups = compute_groups(st.session_state.rows, st.session_state.threshold)
        st.session_state.shipment_snapshot = {k: st.session_state.get(k, "") for k in SHIPMENT_FIELDS}
        st.rerun()

# ----------------------------------------------------------------------
# STEP 4 — Output
# ----------------------------------------------------------------------
if st.session_state.groups:
    st.header("4. Generated declarations")
    groups = st.session_state.groups
    st.write(f"{len(groups)} declaration(s) from {len(st.session_state.rows)} annexure rows.")

    generated_files = []
    for i, g in enumerate(groups, 1):
        template_io = io.BytesIO(st.session_state.template_bytes)
        wb = build_dgd_workbook(template_io, g, st.session_state.shipment_snapshot)
        out_io = io.BytesIO()
        wb.save(out_io)
        out_io.seek(0)
        generated_files.append((f"DGDI-{i}.xlsx", out_io.getvalue()))

        with st.container(border=True):
            st.subheader(f"DGD-{i} \u00b7 UN {g['unNumber']} \u00b7 {g['psn']}")
            st.caption(", ".join(g["materials"]))
            cols = st.columns(4)
            cols[0].metric("Class / Group", f"{g['hazClass']} / {g['pkgGroup']}")
            cols[1].metric("Outer packages", g["outerPackages"])
            cols[2].metric("Gross wt", g["grossWt"])
            cols[3].metric("Net wt", g["netWt"])
            if g["innerPacking"]:
                st.write(f"**Inner packing:** {g['innerPacking']}")
            st.write(f"**UN packing code:** {g['unPackingCode']}")
            st.write(f"**Technical name:** {g['technicalName']}")
            st.download_button(
                f"Download DGDI-{i}.xlsx",
                data=generated_files[-1][1],
                file_name=f"DGDI-{i}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key=f"dl_{i}",
            )

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w") as zf:
        for name, data in generated_files:
            zf.writestr(name, data)
    zip_buffer.seek(0)
    st.download_button(
        "\U0001F4E6 Download all (.zip)",
        data=zip_buffer.getvalue(),
        file_name="DGDI-declarations.zip",
        mime="application/zip",
        type="primary",
    )

st.divider()
st.caption(
    "This tool fills IMO DGD (IMDG) declaration files from your own annexure and source "
    "documents \u2014 it replaces manual data transfer, not your document formats. Review "
    "every generated declaration against your source documents before submission to the carrier."
)
