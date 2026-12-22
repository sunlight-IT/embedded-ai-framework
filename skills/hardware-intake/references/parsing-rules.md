# Parsing and Evidence Rules

These rules govern facts written to `hardware-description.json`. The Agent is responsible for interpreting source materials; configured PDF/image tools expose evidence but do not establish electrical truth by themselves.

## File classification

The source directory has a fixed layout. Read it before reading any file:

```
<source-dir>/
  input/
    sche/        schematics (PDF or raster)
    datasheet/   device manuals
    descript/    written notes and descriptions
  output/        results written by this skill
```

| Directory | Holds | Notes |
| --- | --- | --- |
| `input/sche/` | schematics, PDF or raster | several files = several versions; each version is its own `source` |
| `input/datasheet/` | device manuals | MCU, sensor, regulator, connector; may be empty |
| `input/descript/` | written notes and descriptions | wiring lists, pin tables, debug notes, requirements written up in prose |
| `output/` | results | never a source; never cite it as evidence |

- One directory is one board.
- `sources[].path` is relative to the source root and must start with `input/sche/`, `input/datasheet/` or `input/descript/`.
- All three input subdirectories may exist while some are empty. An empty `input/datasheet/` is a normal state, not an error: record it as an issue and expect pin mux, addresses and timing to stay `needs_review`.
- Files outside `input/`, loose files at either root, or an extra directory are reported. Treat their content by what it is, but do not silently ignore them.
- A file that exists under `input/` but is never referenced by a `source` is reported too — either cite it or say why it carries no evidence.
- A previous run's output reused as input is not independent evidence. If `output/` already holds an older description, diff against it deliberately and say so; do not inherit its claims unverified.
- Duplicate copies of the same document are declared once as the cited source; the other copies are named in an issue rather than cited twice, so one fact never looks independently corroborated by two identical files.
- A file whose content cannot be read (corrupt, encrypted without a password, unsupported format, zero bytes) is reported as unreadable. It is never treated as "no data" and never silently dropped.
- Multiple versions of the same schematic are separate `sources` with the same relative-path style and a distinguishing `description` (for example `rev C` vs `rev B`). A part that is wired differently across versions is a `conflict`, not a silent upgrade to the newest revision.
- A photo, a cropped screenshot, or a partial page is `source.type = "image"` even when it shows schematic content. Facts established only from a partial view cannot be `confirmed` for the whole board.
- Written notes (`text`) are evidence for what the author intended, not for what is physically connected, unless the note is a wiring list produced from the layout.

## Source locators

Locators are one-based unless explicitly stated otherwise.

- PDF: cite a one-based `page`; add `region: [left, top, right, bottom]` when a visual inspection supports the fact.
- Image: cite a stable image-relative `region` when it can be determined. If only the entire image can be identified, omit the region and explicitly mark any visually ambiguous fact `needs_review`.
- Text or Markdown: cite one-based `line_start` and `line_end`; preserve a short exact excerpt when practical.
- A locator must identify evidence relevant to the fact. A page that merely contains the same device is not evidence for an unrelated pin connection.
- Each fact's `source_refs` must agree with its evidence `source_id` values. All referenced source IDs must exist in the document's `sources` array.
- Keep paths relative to the user-selected source directory.

### Page numbering

Three conventions collide, and mixing them silently corrupts evidence:

- The schema requires `page >= 1` (one-based).
- `workbuddy-pdf -f structure` reports `source.page` **zero-based**.
- `workbuddy-pdf -f png` writes `page-0001.png`, i.e. **one-based**.

Convert everything to one-based before writing. When the printed page number differs from the file page order, say both in the excerpt (`printed P3 / file page 5`). Never add 1 twice.

### Region coordinate system

A `region` is meaningless without a reference frame, so each source uses exactly one:

- Pixel coordinates in the image rendered from that source at a fixed DPI, origin at the top-left, `[left, top, right, bottom]`, with `right > left` and `bottom > top`.
- Record the DPI in the source's `description` (for example `rev C schematic, regions measured at 150 dpi`). Do not mix DPIs inside one source.
- For a standalone image source, the region is in the image's own pixel space with the same origin and ordering.
- If a region cannot be determined, omit it rather than inventing one, and mark the affected fact `needs_review`.

### Coordinate-based label matching

When the schematic PDF is CAD-exported, `workbuddy-pdf -f dxf` yields every text object with its insertion point plus the wire polylines. Matching a net label to a pin by coordinate is stronger evidence than eyeballing a whole page:

- A label and a pin name sitting on the same y with adjacent x belong to the same pin row; a pin number one row above the name confirms the pin index.
- Left-hand pins and right-hand pins are separate columns; do not match across the symbol body.
- Record the result as `confirmed` for "this label attaches to this physical pin", because the geometry is explicit.
- Deriving a port name from a combined pin label (`PB7/PB8`) is `inferred`, not `confirmed`: the package bonds several ports to one pad and the datasheet decides which port can serve the required function. Explain that reasoning in `reason`.
- Do not attempt to reconstruct the netlist from polyline connectivity. Dense sheets produce false junctions, whole-sheet merges, and wrong nets. If connectivity is not stated by a label, follow only the short stub that leaves the pin and see where it ends:
  - a continuous wire ending on a `GND` or `3.3V` symbol is that rail — `confirmed`, and say so in the excerpt;
  - a vertical wire that passes through several pin ends is one node serving all of them (address and mode straps are usually drawn this way);
  - an X cross at the pin end is no-connect, not a net. A pin name printed inside the symbol can still be wrong for the fitted part — check the device datasheet pin table before treating that name as a function;
  - a wire that leaves the pin and reaches nothing identifiable stays `needs_review`.
- "No net label" is not "no connection". Strap pins are routinely wired straight to a power symbol without any name. Deciding they are unreadable without following the stub is a wrong answer, not a cautious one.
- Because this route works in text/point space, no pixel `region` exists for these facts. Cite the page and keep the excerpt specific about what the geometry showed. That is a complete locator; do not fabricate a region to look thorough.

## Digests

- Record a SHA-256 only when an existing host capability can compute it (`sha256sum <file>`, or `certutil -hashfile <file> SHA256` on Windows).
- If the command is unavailable, write `sha256: null`. Never invent a digest, copy one from another file, or install a dependency to produce it.
- A digest identifies the bytes that were analyzed. If the file changes afterwards, recompute it; a stale digest is worse than no digest.

## Confidence and conflict

- `confirmed`: directly stated in a legible source, or a connection is unambiguously shown by a continuous wire/net label and the visual context agrees.
- `inferred`: a reasoned interpretation is supported by cited evidence but is not explicitly stated. Explain the inference in `reason`; downstream stages must not treat it as confirmed.
- `needs_review`: source is incomplete, unreadable, visually ambiguous, or depends on an assumption requiring user or authoritative-reference confirmation.
- `conflict`: two or more cited sources make incompatible claims. Preserve each candidate and its evidence; do not choose one silently.

Do not use numerical confidence as a substitute for evidence or status. Propagate uncertainty: a net/interface is not `confirmed` if a required member connection is ambiguous.

Text read through an OCR path is never `confirmed` by itself. If the value matters and only OCR produced it, cite the page image as the evidence and keep the status at `needs_review`.

## Connectivity and normalization

- Keep MCU physical pin, MCU peripheral signal, device pin, and net identity as separate facts. For example, `SPI4_SCK -> PE2` and `SPI4_SCK -> sensor.SCLK` are separate evidence-backed net members.
- A shared SPI/I2C/UART bus is one bus with multiple device endpoints; represent each device's separate chip select/reset/interrupt as its own net/interface signal.
- A named net on two pages may be joined only when the page labels and project context unambiguously establish a matching cross-page net. Cite both locations.
- A line crossing is not a junction unless the schematic's junction marker or unambiguous continuity shows it is connected. Treat raster ambiguity as `needs_review`.
- Do not merge nets or component identities solely because names look similar. Record aliases only when the sources establish equivalence.
- A schematic pin label such as `SPI4_SCK` is evidence of the printed label, not proof that the target MCU package supports that alternate function. Verify MCU pin mux against authoritative MCU documentation in a later stage.
- Do not derive SPI mode, frequency, bit order, word size, active polarity, voltage tolerance, or timing from a bus name. Leave unavailable configuration values null and add an issue if a downstream decision depends on them.
- A constraint (`constraints`) records a board-level requirement the document actually states, such as a required pull-up value, an active-low chip select noted on the schematic, or a shared-reset dependency. Device datasheet limits do not belong here; they belong to the datasheet stage.

## MCU capability block (`target.mcu`)

`target.mcu` records the fitted MCU's build-relevant capability facts from the MCU datasheet/reference manual so downstream tools can select a build profile without guessing from the part number. It is optional for reading older documents, but every new or refreshed description should include it when an MCU databook is available. If the databook is missing or unreadable, omit `target.mcu` (or leave values out with an issue); never guess or copy values from another board.

When present, the block is complete: `vendor`, `core`, `fpu`, `float_abi`, `toolchain_family`, `endianness`, and `memory` are all required, and each non-memory field is a `fact` (`value`, `status`, `source_refs`, `evidence`, optional `reason`). Use canonical, tool-consumable values:

- `vendor`: manufacturer name, e.g. `STMicroelectronics`.
- `core`: lowercase Arm core identifier used by GNU/CMSIS tooling, e.g. `cortex-m3` (write `cortex-m0plus` for Cortex-M0+). The fact is the fitted core, not a marketing family name.
- `fpu`: `none` when the fitted MCU has no hardware FPU, otherwise the canonical FPU name such as `fpv4-sp-d16` or `fpv5-d16`.
- `float_abi`: the intended Arm EABI variant for this hardware/toolchain profile — `soft`, `softfp`, or `hard`. A no-FPU part can only use `soft`; with an FPU, ABI remains a project choice, so do not mark `hard`/`softfp` `confirmed` unless the project chose it or an authoritative project document states it. Keep the reasoning in `reason` when inferred.
- `toolchain_family`: e.g. `arm-none-eabi` for a bare-metal ARM toolchain. This is a build-facing consequence of the documented core/ecosystem; mark it `inferred` when the datasheet does not literally name the toolchain.
- `endianness`: `little` or `big`. For Arm Cortex-M this is normally inferred from the documented core architecture unless the databook states it directly.
- `memory.flash` / `memory.ram`: non-empty arrays of internal memory regions; each region has `base_address` and `size_bytes` as integer-valued facts (`size_bytes > 0`, no hex strings or unit suffixes). Put each bank/contiguous region in its own entry; do not include external memories, option bytes, or peripheral address ranges. Cite the memory-map figure/table for addresses and size, or combine separate pages in the evidence list.

Evidence/status rules:

- `core`, memory addresses/sizes and other literal databook statements are normally `confirmed` with a page locator and short excerpt. Deriving the device's flash/RAM capacity from the ordering-code suffix is allowed only when the fitted part number is itself confirmed and the databook's ordering table is cited; explain it in `reason`.
- `fpu: none` obtained only from absence of an FPU in a feature list is `inferred`, not `confirmed`. If the databook explicitly says there is no FPU, it may be `confirmed`; otherwise explain the core/capability reasoning in `reason`.
- `float_abi`, `toolchain_family` and `endianness` derived from the core/FPU are build-facing inferences unless directly stated by an authoritative source; mark them `inferred` and explain.
- Do not substitute examples, other family members' memory sizes, or generic Cortex-M data for the fitted part. If a value cannot be located in the supplied databook, leave `target.mcu` absent or raise an issue/question instead of filling plausible defaults.
- Downstream tools may auto-fill build parameters only from `target.mcu` facts whose own status is `confirmed`; `inferred`/`needs_review`/`conflict` values are hints for user confirmation, not automatic facts. `target.mcu` describes chip capability only — it does not verify board pin mux, peripheral configuration, clock limits, or the project's linker/startup files.

## Required review questions

When a missing or conflicting fact blocks a downstream decision, write `review-questions.json` as an array of objects. The full shape, with a matching description, is in `review-questions.example.json`:

```json
{
  "id": "confirm-sensor-interrupt",
  "issue_id": "unresolved-sensor-interrupt",
  "question": "Which MCU pin is connected to the sensor interrupt output?",
  "affected_fields": ["nets.sensor-int", "interfaces.sensor-spi.signals.int"],
  "candidates": [
    {
      "value": "PG3",
      "evidence": [
        {
          "source_id": "board-schematic",
          "locator": {"page": 4},
          "excerpt": "PG3 label near INT net"
        }
      ]
    }
  ],
  "recommendation": null,
  "impact": "The driver cannot configure or validate the interrupt path until this pin is confirmed.",
  "status": "open"
}
```

Use an empty `candidates` list when the sources provide no defensible candidate. Recommendations must be labeled as recommendations, cite their basis, and never be silently promoted to confirmed facts. Set `status` to `answered` only after the user supplies an answer, then update the hardware description and its evidence/source references.

Rules for questions:

- One question, one decision. Do not bundle "which pin, which polarity, and which pull-up" into one entry.
- `id` is stable across revisions so a later run can match an earlier answer.
- `issue_id` points at the `issues[].id` it resolves. It is optional, but omitting it on a blocking issue is reported as a gap by the checker, because nothing then ties the answer back to the fact that blocked the work.
- `affected_fields` uses dotted paths into the description (`nets.<id>.members[0].pin`), not prose.
- Every `blocking` issue that needs a human answer gets a question; a blocking issue nobody can answer gets a stated assumption in the report instead.
- Mark a question `answered` only after applying the answer to the description in the same pass. An `answered` question whose issue is still `open` is an error, not a state worth shipping.

## Readiness

The overall document status is:

- `completed` only when the requested hardware facts are present and no blocking unresolved issue affects the intended driver task.
- `needs_review` when a required fact is missing, inferred but unconfirmed, or visually ambiguous.
- `conflict` when sources disagree on a decision-relevant fact.

An issue with `severity: "blocking"` and `status: "open"` prevents a claim of readiness. A completed first-layer description is not a datasheet interpretation, a driver implementation, or a hardware test result.

## Self-check

Run the bundled checker before reporting:

```bash
python "<skill_dir>/scripts/check_description.py" hardware-description.json \
    --layout <source-dir> --questions review-questions.json
```

`--layout` alone checks only the directory structure (`sche/`, `datasheet/`, `descript/`, loose files, empty dirs) and needs no description file. With a description it also verifies that every `sources[].path` sits under one of the three directories and exists, and reports input files that no source references.

It validates required keys, ID uniqueness, evidence/source cross-reference integrity, locator shape and one-based page numbers, inferred/conflict preconditions, the `completed`-with-open-blocking contradiction, and the issue/question linkage (a blocking issue with no question, or an answered question whose issue is still open, both surface here). It cannot verify that an excerpt really appears at the cited locator — re-read the page for anything that matters.
