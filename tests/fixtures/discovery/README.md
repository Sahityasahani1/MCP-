# Golden Search-Quality Evaluation Dataset & Rubric [P0.3]

`golden_queries.json` contains **60 curated evaluation queries** spanning **13 ML research & tabular domains** plus negative/out-of-scope and ambiguous edge queries.

## Schema per Entry
- `id`: Stable identifier (`GQ-001` .. `GQ-060`)
- `query`: Natural-language user prompt matching real AMRA chat phrasing
- `domain`: Domain slug (e.g. `gnn_fraud`, `housing_regression`, `pinns_battery`, `negative_zero_result`)
- `intent`: Expected intent class (`papers`, `datasets`, `both`, `meta`, `zero_result`)
- `expect_zero_results`: `true` if no matching catalog/fixture result should be fabricated or substituted
- `expected_paper_ids`: Canonical arXiv IDs (without version) or OpenAlex Work IDs relevant to the query
- `expected_dois`: Canonical DOI URLs for relevant papers
- `expected_dataset_ids`: Canonical dataset identifiers (`owner/name`, `openml:<did>`, `uci:<id>`, etc.)
- `acceptable_sources`: Expected upstream registries (`arXiv`, `OpenAlex`, `Kaggle`, `Hugging Face`, `OpenML`, `UCI`)
- `require_oa_pdf`: `true` when open-access PDF verification is expected on top results
- `disallowed_fallback_ids`: Off-topic catalog items that must NEVER appear on negative/out-of-domain queries
- `notes`: Labelling rationale and targeted failure mode

## Labelling Rubric
1. **Relevance (`1` vs `0`):** A paper/dataset is a hit only if its domain, task, and target concept directly satisfy the query (substring accidents like `housing` matching `warehouse` score `0`).
2. **Negative Queries:** Fiction, gibberish, or completely off-domain prompts (`expect_zero_results: true`) must score `zero_result_accuracy = 1.0` with **zero** silent catalog substitutions.
3. **Ambiguous / Meta Queries:** Questions explicitly about AMRA's own architecture should route to `meta`, whereas topical questions containing `"explain ... papers"` must still search literature.
4. **Metrics (`tests/eval_search_quality.py`):**
   - `recall_at_10`, `ndcg_at_10`, `mrr` (literature retrieval against expected papers/DOIs)
   - `top3_dataset_relevance_hit` (whether at least one expected relevant dataset appears in top 3)
   - `oa_pdf_availability` (fraction of expected paper queries with verified OA PDF links)
   - `duplicate_rate` (cross-source duplicate title/DOI/ID rate)
   - `degraded_fallback_rate` (silent fallback rate on normal live/fixture queries; target `0.0`)
   - `zero_result_accuracy` (correctly returning empty + non-fabricated results on negative queries)
