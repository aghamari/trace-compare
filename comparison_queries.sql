-- SQL Queries for Embsim vs Origami Trace Comparison
-- Extracted from trace_comparison_summary.xlsx

-- @query: total_kernel_time
-- Total kernel execution time
SELECT SUM(dur) / 1000000.0 as total_kernel_ms FROM slice WHERE cat = 'kernel';

-- @query: top_20_kernels
-- @align: name
-- Top 20 kernels by total execution time
SELECT name, COUNT(*) as calls, SUM(dur)/1000000.0 as total_ms FROM slice WHERE cat = 'kernel' GROUP BY name ORDER BY total_ms DESC LIMIT 20;

-- @query: category_breakdown
-- @align: cat
-- Breakdown by category
SELECT cat, COUNT(*) as cnt, SUM(dur)/1000000.0 as total_ms FROM slice WHERE dur > 0 GROUP BY cat ORDER BY total_ms DESC;

-- @query: wvSplitK_by_variant
-- @align: name
-- wvSplitK duration per variant
SELECT name, COUNT(*) as call_count, SUM(dur) / 1000000.0 as total_ms, AVG(dur) / 1000.0 as avg_us, MIN(dur) / 1000.0 as min_us, MAX(dur) / 1000.0 as max_us FROM slice WHERE name LIKE '%wvSplitK%' GROUP BY name ORDER BY total_ms DESC;

-- @query: wvSplitK_total
-- wvSplitK total summary
SELECT COUNT(*) as call_count, SUM(dur) / 1000000.0 as total_ms FROM slice WHERE name LIKE '%wvSplitK%';

-- @query: gemm_total
-- GEMM (Cijk) total summary
SELECT COUNT(*) as gemm_calls, SUM(dur) / 1000000.0 as total_gemm_ms FROM slice WHERE cat = 'kernel' AND name LIKE '%Cijk%';

-- @query: top_10_gemm
-- @align: name
-- Top 10 GEMM kernels by time
SELECT name, COUNT(*) as calls, SUM(dur)/1000000.0 as total_ms, AVG(dur)/1000.0 as avg_us FROM slice WHERE cat = 'kernel' AND name LIKE '%Cijk%' GROUP BY name ORDER BY total_ms DESC LIMIT 10;

-- @query: hip_runtime_api
-- @align: name
-- HIP Runtime API breakdown
SELECT name, COUNT(*) as calls, SUM(dur) / 1000000.0 as total_ms, AVG(dur) / 1000.0 as avg_us FROM slice WHERE cat = 'cuda_runtime' GROUP BY name ORDER BY total_ms DESC LIMIT 15;

-- @query: launch_apis
-- @align: name
-- Launch-related APIs
SELECT name, COUNT(*) as calls, SUM(dur) / 1000000.0 as total_ms, AVG(dur) / 1000.0 as avg_us FROM slice WHERE name LIKE '%launch%' OR name LIKE '%Launch%' GROUP BY name ORDER BY total_ms DESC;
