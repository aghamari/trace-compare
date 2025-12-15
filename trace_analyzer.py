#!/usr/bin/env python3
"""
Trace Analyzer - Analyze Perfetto traces using SQL queries and export to Excel.

Supports comparing two traces with LCS alignment.
Supports connecting to running trace_processor HTTP servers.
Color codes comparison results (green = new is better, red = new is worse).
"""

import argparse
import sys
from pathlib import Path
from dataclasses import dataclass
from typing import Optional, Union
import re

try:
    from perfetto.trace_processor import TraceProcessor
except ImportError:
    print("Error: perfetto package not installed. Run: pip install perfetto")
    sys.exit(1)

try:
    import pandas as pd
except ImportError:
    print("Error: pandas package not installed. Run: pip install pandas openpyxl")
    sys.exit(1)

try:
    from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
    from openpyxl.utils.dataframe import dataframe_to_rows
    from openpyxl.formatting.rule import FormulaRule
except ImportError:
    print("Error: openpyxl package not installed. Run: pip install openpyxl")
    sys.exit(1)


# Color definitions
GREEN_FILL = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
RED_FILL = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
HEADER_FILL = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
HEADER_FONT = Font(color="FFFFFF", bold=True)
LIGHT_GRAY_FILL = PatternFill(start_color="F2F2F2", end_color="F2F2F2", fill_type="solid")


@dataclass
class SQLQuery:
    """Represents a named SQL query."""
    name: str
    sql: str
    align_column: Optional[str] = None  # Column to use for LCS alignment
    lower_is_better: list[str] = None   # Columns where lower values are better


def parse_sql_file(sql_file: Path) -> list[SQLQuery]:
    """
    Parse a SQL file with multiple named queries.

    Format:
    -- @query: query_name
    -- @align: column_name  (optional, for LCS alignment)
    -- @lower_is_better: col1, col2  (optional, columns where lower is better)
    SELECT ...;

    -- @query: another_query
    SELECT ...;
    """
    content = sql_file.read_text()
    queries = []

    # Split by query markers
    pattern = r'--\s*@query:\s*(\S+)\s*\n(.*?)(?=--\s*@query:|$)'
    matches = re.findall(pattern, content, re.DOTALL | re.IGNORECASE)

    for match in matches:
        name = match[0].strip()
        block = match[1]

        # Extract align column
        align_match = re.search(r'--\s*@align:\s*(\S+)', block, re.IGNORECASE)
        align_col = align_match.group(1).strip() if align_match else None

        # Extract lower_is_better columns
        lower_match = re.search(r'--\s*@lower_is_better:\s*(.+?)$', block, re.IGNORECASE | re.MULTILINE)
        lower_cols = None
        if lower_match:
            lower_cols = [c.strip() for c in lower_match.group(1).split(',')]

        # Extract SQL (everything that's not a directive)
        sql_lines = []
        for line in block.split('\n'):
            stripped = line.strip()
            if stripped.startswith('--') and '@' in stripped:
                continue  # Skip directive lines
            sql_lines.append(line)
        sql = '\n'.join(sql_lines).strip().rstrip(';').strip()

        if sql:
            queries.append(SQLQuery(name=name, sql=sql, align_column=align_col, lower_is_better=lower_cols))

    if not queries:
        # Fallback: treat entire file as single query
        sql = content.strip().rstrip(';')
        if sql:
            queries.append(SQLQuery(name="query", sql=sql))

    return queries


def lcs_align(seq1: list, seq2: list) -> list[tuple[Optional[int], Optional[int]]]:
    """
    Align two sequences using Longest Common Subsequence algorithm.

    Returns list of (idx1, idx2) pairs where:
    - (i, j) means seq1[i] matches seq2[j]
    - (i, None) means seq1[i] has no match in seq2
    - (None, j) means seq2[j] has no match in seq1
    """
    m, n = len(seq1), len(seq2)

    # Build LCS table
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if seq1[i-1] == seq2[j-1]:
                dp[i][j] = dp[i-1][j-1] + 1
            else:
                dp[i][j] = max(dp[i-1][j], dp[i][j-1])

    # Backtrack to find alignment
    matches = []
    i, j = m, n

    while i > 0 and j > 0:
        if seq1[i-1] == seq2[j-1]:
            matches.append((i-1, j-1))
            i -= 1
            j -= 1
        elif dp[i-1][j] > dp[i][j-1]:
            i -= 1
        else:
            j -= 1

    matches.reverse()

    # Build full alignment including unmatched items
    result = []
    pi = pj = 0  # Current position in seq1, seq2

    for (i1, j1) in matches:
        # Add unmatched items before this match
        while pi < i1:
            result.append((pi, None))
            pi += 1
        while pj < j1:
            result.append((None, pj))
            pj += 1
        # Add the match
        result.append((i1, j1))
        pi = i1 + 1
        pj = j1 + 1

    # Add remaining unmatched items
    while pi < m:
        result.append((pi, None))
        pi += 1
    while pj < n:
        result.append((None, pj))
        pj += 1

    return result


def run_query(tp: TraceProcessor, sql: str) -> pd.DataFrame:
    """Execute SQL query and return as DataFrame."""
    result = tp.query(sql)
    rows = []
    columns = None

    for row in result:
        if columns is None:
            columns = list(row.__dict__.keys())
        rows.append([getattr(row, col) for col in columns])

    if not rows:
        return pd.DataFrame()

    return pd.DataFrame(rows, columns=columns)


def is_time_column(col_name: str) -> bool:
    """Check if column name suggests it's a time metric (lower is better)."""
    col_lower = col_name.lower()
    time_indicators = ['_ms', '_us', '_ns', '_sec', 'time', 'dur', 'latency', 'elapsed']
    return any(ind in col_lower for ind in time_indicators)


def align_dataframes(df1: pd.DataFrame, df2: pd.DataFrame,
                     align_col: str, suffix1: str = "_new",
                     suffix2: str = "_baseline") -> pd.DataFrame:
    """
    Align two DataFrames using LCS on the specified column.
    """
    if df1.empty and df2.empty:
        return pd.DataFrame()

    if align_col not in df1.columns or align_col not in df2.columns:
        print(f"Warning: align column '{align_col}' not found, concatenating instead")
        df1_copy = df1.copy()
        df2_copy = df2.copy()
        df1_copy.columns = [f"{c}{suffix1}" for c in df1_copy.columns]
        df2_copy.columns = [f"{c}{suffix2}" for c in df2_copy.columns]
        return pd.concat([df1_copy, df2_copy], axis=1)

    seq1 = df1[align_col].tolist()
    seq2 = df2[align_col].tolist()

    alignment = lcs_align(seq1, seq2)

    # Build aligned dataframe with interleaved columns for comparison
    aligned_rows = []
    original_cols = [c for c in df1.columns if c != align_col]

    for idx1, idx2 in alignment:
        row = {}

        # Add alignment column first (use the matched value)
        if idx1 is not None:
            row[align_col] = seq1[idx1]
        elif idx2 is not None:
            row[align_col] = seq2[idx2]

        # Interleave columns: new, baseline, diff for each metric
        for col in original_cols:
            col_new = f"{col}{suffix1}"
            col_base = f"{col}{suffix2}"

            if idx1 is not None:
                row[col_new] = df1.iloc[idx1][col]
            else:
                row[col_new] = None

            if idx2 is not None and col in df2.columns:
                row[col_base] = df2.iloc[idx2][col]
            else:
                row[col_base] = None

        aligned_rows.append(row)

    return pd.DataFrame(aligned_rows)


def apply_comparison_formatting(ws, df: pd.DataFrame, new_suffix: str, baseline_suffix: str,
                                lower_is_better_cols: Optional[list[str]] = None):
    """
    Apply color formatting to comparison columns.
    Green = new is better, Red = new is worse.
    """
    # Style header row
    for cell in ws[1]:
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal='center', wrap_text=True)

    # Find pairs of columns to compare
    columns = list(df.columns)
    col_pairs = []  # (new_col_idx, baseline_col_idx, is_lower_better)

    for i, col in enumerate(columns):
        if col.endswith(new_suffix):
            base_col = col.replace(new_suffix, baseline_suffix)
            if base_col in columns:
                base_idx = columns.index(base_col)
                # Determine if lower is better for this column
                metric_name = col.replace(new_suffix, '')
                is_lower_better = is_time_column(col)
                if lower_is_better_cols:
                    # Check if any specified column matches
                    for lib_col in lower_is_better_cols:
                        if lib_col in metric_name or metric_name in lib_col:
                            is_lower_better = True
                            break
                col_pairs.append((i, base_idx, is_lower_better))

    # Apply formatting to data rows
    for row_idx in range(2, ws.max_row + 1):
        for new_col_idx, base_col_idx, is_lower_better in col_pairs:
            new_cell = ws.cell(row=row_idx, column=new_col_idx + 1)
            base_cell = ws.cell(row=row_idx, column=base_col_idx + 1)

            try:
                new_val = new_cell.value
                base_val = base_cell.value

                if new_val is None or base_val is None:
                    continue

                new_val = float(new_val)
                base_val = float(base_val)

                if base_val == 0:
                    continue

                # Calculate if new is better
                if is_lower_better:
                    # Lower is better: green if new < baseline
                    if new_val < base_val * 0.99:  # >1% improvement
                        new_cell.fill = GREEN_FILL
                    elif new_val > base_val * 1.01:  # >1% regression
                        new_cell.fill = RED_FILL
                else:
                    # Higher is better: green if new > baseline
                    if new_val > base_val * 1.01:  # >1% improvement
                        new_cell.fill = GREEN_FILL
                    elif new_val < base_val * 0.99:  # >1% regression
                        new_cell.fill = RED_FILL

            except (ValueError, TypeError):
                continue

    # Auto-fit column widths (approximate)
    for col_idx, col_name in enumerate(columns, 1):
        max_length = len(str(col_name))
        for row in ws.iter_rows(min_row=2, min_col=col_idx, max_col=col_idx):
            for cell in row:
                try:
                    if cell.value:
                        max_length = max(max_length, len(str(cell.value)[:50]))
                except:
                    pass
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = min(max_length + 2, 50)


def parse_trace_source(source: str) -> Union[Path, str]:
    """
    Parse a trace source - can be a file path or HTTP address (host:port).
    """
    # Check if it looks like a host:port address
    if re.match(r'^[\w.-]+:\d+$', source) or source.startswith('http://') or source.startswith('https://'):
        return source  # Return as-is for HTTP connection
    return Path(source)


def connect_trace_processor(source: Union[Path, str]) -> TraceProcessor:
    """
    Connect to a trace processor - either load a file or connect to HTTP server.
    """
    if isinstance(source, Path):
        print(f"Loading trace file: {source}")
        return TraceProcessor(trace=str(source))
    else:
        # HTTP connection - perfetto Python API needs http:// prefix for proper URL parsing
        addr = source
        if not addr.startswith('http://') and not addr.startswith('https://'):
            addr = f"http://{addr}"
        print(f"Connecting to trace_processor at: {addr}")
        return TraceProcessor(addr=addr)


def analyze_traces(trace_sources: list[Union[Path, str]], sql_file: Path,
                   output_file: Path, trace_names: Optional[list[str]] = None):
    """
    Analyze one or two traces and output results to Excel.
    First trace = new/experimental, Second trace = baseline.
    Supports both file paths and HTTP server addresses (host:port).
    """
    queries = parse_sql_file(sql_file)
    if not queries:
        print("Error: No valid SQL queries found in file")
        sys.exit(1)

    print(f"Loaded {len(queries)} queries from {sql_file}")

    # Connect to trace processors
    tps = []
    for source in trace_sources:
        tp = connect_trace_processor(source)
        tps.append(tp)

    # Set trace names
    if trace_names is None:
        trace_names = []
        for source in trace_sources:
            if isinstance(source, Path):
                trace_names.append(source.stem)
            else:
                # Use port number as name for HTTP connections
                trace_names.append(source.split(':')[-1])

    # Ensure we have enough names
    while len(trace_names) < len(tps):
        trace_names.append(f"trace_{len(trace_names)+1}")

    if len(tps) == 2:
        print(f"\nComparing: {trace_names[0]} (new) vs {trace_names[1]} (baseline)")
        print("Color coding: GREEN = new is better, RED = new is worse\n")

    # Run queries and collect results
    from openpyxl import Workbook
    wb = Workbook()
    wb.remove(wb.active)  # Remove default sheet

    for query in queries:
        print(f"Running query: {query.name}")

        if len(tps) == 1:
            # Single trace
            df = run_query(tps[0], query.sql)
            ws = wb.create_sheet(title=query.name[:31])
            for r_idx, row in enumerate(dataframe_to_rows(df, index=False, header=True), 1):
                for c_idx, value in enumerate(row, 1):
                    ws.cell(row=r_idx, column=c_idx, value=value)
            # Style header
            for cell in ws[1]:
                cell.fill = HEADER_FILL
                cell.font = HEADER_FONT
        else:
            # Multiple traces - align if align_column specified
            dfs = [run_query(tp, query.sql) for tp in tps]

            suffix_new = f"_{trace_names[0]}"
            suffix_base = f"_{trace_names[1]}"

            if query.align_column and len(dfs) == 2:
                df = align_dataframes(dfs[0], dfs[1], query.align_column,
                                     suffix_new, suffix_base)
            else:
                # No alignment - add trace name as column and concat
                for i, tdf in enumerate(dfs):
                    tdf.insert(0, '_trace', trace_names[i])
                df = pd.concat(dfs, ignore_index=True)

            # Create worksheet
            ws = wb.create_sheet(title=query.name[:31])
            for r_idx, row in enumerate(dataframe_to_rows(df, index=False, header=True), 1):
                for c_idx, value in enumerate(row, 1):
                    ws.cell(row=r_idx, column=c_idx, value=value)

            # Apply comparison formatting
            if query.align_column:
                apply_comparison_formatting(ws, df, suffix_new, suffix_base, query.lower_is_better)
            else:
                # Just style header for non-aligned data
                for cell in ws[1]:
                    cell.fill = HEADER_FILL
                    cell.font = HEADER_FONT

        print(f"  -> {len(df)} rows")

    # Save workbook
    wb.save(output_file)
    print(f"\nResults written to: {output_file}")

    # Close trace processors
    for tp in tps:
        tp.close()


def main():
    parser = argparse.ArgumentParser(
        description="Analyze Perfetto traces using SQL queries and export to Excel",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
SQL File Format:
  -- @query: kernel_stats
  -- @align: kernel_name
  -- @lower_is_better: total_ms, avg_us
  SELECT name as kernel_name, dur, ts FROM slice WHERE category = 'hip';

  -- @query: gpu_counters
  SELECT * FROM gpu_counter_track;

Directives:
  @query: <name>           - Names the query (becomes Excel sheet name)
  @align: <column>         - Column to use for LCS alignment between traces
  @lower_is_better: <cols> - Comma-separated columns where lower values are better

Color Coding (when comparing two traces):
  GREEN = new trace (first) is better than baseline (second)
  RED   = new trace is worse than baseline

Examples:
  # Single trace analysis
  %(prog)s trace.perfetto-trace -s queries.sql -o results.xlsx

  # Compare two traces (first=new, second=baseline)
  %(prog)s new.pb baseline.pb -s queries.sql -o comparison.xlsx -n new baseline

  # Connect to running trace_processor HTTP servers
  %(prog)s localhost:9001 localhost:9002 -s queries.sql -o comparison.xlsx -n embsim noeq
"""
    )

    parser.add_argument('traces', nargs='+', type=str,
                        help='Trace file(s) or HTTP server(s) host:port (first=new, second=baseline)')
    parser.add_argument('-s', '--sql', type=Path, required=True,
                        help='SQL file with queries')
    parser.add_argument('-o', '--output', type=Path, default=Path('trace_analysis.xlsx'),
                        help='Output Excel file (default: trace_analysis.xlsx)')
    parser.add_argument('-n', '--names', nargs='+',
                        help='Names for traces (used as column suffixes)')

    args = parser.parse_args()

    # Parse trace sources (files or HTTP addresses)
    trace_sources = [parse_trace_source(t) for t in args.traces]

    # Validate file inputs (skip validation for HTTP addresses)
    for source in trace_sources:
        if isinstance(source, Path) and not source.exists():
            print(f"Error: Trace file not found: {source}")
            sys.exit(1)

    if not args.sql.exists():
        print(f"Error: SQL file not found: {args.sql}")
        sys.exit(1)

    if len(trace_sources) > 2:
        print("Warning: Only first 2 traces will be compared with LCS alignment")

    analyze_traces(trace_sources, args.sql, args.output, args.names)


if __name__ == '__main__':
    main()
