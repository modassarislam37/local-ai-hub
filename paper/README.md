# Paper: Local AI Hub

`main.tex` + `references.bib`: a full draft (abstract, introduction, related work, system, evaluation
method, results, engineering lessons, limitations, appendix). **The results are from pilot-scale runs**
(10–20 items per experiment, 16 Dec 2026, on a 24 GB Apple M5); rerun at full size before submitting and
update the numbers from `experiments/results/REPORT.md`. No red `[TBD]` is left;
the author block is a placeholder.

## Compile

No LaTeX is installed on this machine. Either upload both files to Overleaf (pdfLaTeX), or install
MacTeX / `brew install tectonic` and run `tectonic main.tex`.
For a venue, move the content into its template (ACL, NeurIPS workshop, etc.) and check its page limit.

## Before submitting

1. Run the experiments at full size: `backend/.venv/bin/python -m experiments.run e1` (then e2 with
   `--embed-model nomic-embed-text`, e3 with `--batch-size 1` on 24 GB, e4) and `... -m experiments.run report`.
   For E4 to show what feedback adds, include models with different strengths (e.g. a coding model).
2. Fill every `[TBD]` (search for `\TBD`), including hardware and model versions from `manifest.json`.
3. Write each Results subsection **from the numbers**, and report negative or null results as they are.
   Then rewrite the abstract and conclusion sentences to match.
4. Add your university to the author block if you publish under it, and the public repository URL.
5. Check every reference in `references.bib` against the publisher's version.
6. Optional: add a figure (architecture diagram, E4 learning curve).
7. Publish the code (the repository has no commits yet) so reviewers can reproduce the runs.
8. If you use AI assistance in writing, follow the venue's disclosure policy.
