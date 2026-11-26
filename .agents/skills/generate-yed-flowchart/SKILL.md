---
name: generate-yed-flowchart
description: Generate a GOST-style algorithm flowchart for a BMSTU LaTeX report, create editable JSON plus GraphML/SVG/PDF artifacts, insert the figure into report prose, and validate the final PDF. Use whenever the user asks to create, draw, add, regenerate, or insert a flowchart, block diagram, algorithm diagram, GraphML, or yEd diagram in the report.
---

# Generate yEd flowchart for a report

Create the flowchart and insert it into the report; do not stop after generating an image.

1. Read `references/diagram-schema.md` before composing JSON.
2. Choose a stable lowercase kebab-case name. Create `src/images/flowcharts/<name>.json` containing semantic `nodes`, `edges`, comments, and required `start2` pairs only. Do not create the initial `diagram.layout`, positions, merge cells, or manual routes. The Python generator owns the first layout.
3. Use exactly one entry and one exit `terminator`. Give every ordinary block one flow output and every `decision` exactly two distinctly labelled outputs. Prefer labels `Да` and `Нет`; `Да` is the downward main branch and `Нет` exits right.
4. Run from the report root:

   ```bash
   make generate-flowcharts
   ```

   This updates the JSON with a reproducible grid layout, writes GraphML and SVG to `build/images/flowcharts/`, and converts the SVG to `src/images/<name>.pdf`.
5. Treat every generator warning as unfinished work. In particular, resolve `W_NONSTANDARD_FLOW_PATH` and split `W_LONG_LINEAR_SEGMENT` with paired `start2` connectors, then rerun generation with the layout rebuilt by the Makefile.
6. Inspect `build/images/flowcharts/<name>.svg` or render a temporary PNG with `scripts/flowchart/render_preview.py`. Verify readable text, correct shapes, `Да` down, `Нет` right, continuous merges, one end, and no block crossings.
7. Insert the generated PDF into the relevant `src/*.tex`. Introduce it in prose, then add a figure and explain its meaning afterward:

   ```latex
   На рисунке~\ref{fig:<label>} представлена блок-схема алгоритма ...

   \begin{figure}[H]
       \centering
       \includegraphics[width=0.9\textwidth]{<name>.pdf}
       \caption{Блок-схема алгоритма ...}
       \label{fig:<label>}
   \end{figure}
   ```

   Use only the image basename in `\includegraphics`; keep `\label` after `\caption` and make the label unique.
8. Run `make pdf`. Inspect the page in `build/report.pdf`; adjust figure width or placement only in LaTeX. Change diagram semantics in JSON and let the script rebuild layout instead of hand-editing generated SVG, PDF, GraphML, or coordinates.

Keep JSON as the editable source. Do not edit files below `build/` or the generated `src/images/<name>.pdf` manually.
