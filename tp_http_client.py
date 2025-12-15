#!/usr/bin/env python3
"""
Direct HTTP client for trace_processor that bypasses the perfetto Python library.
Works with trace_processor running in --httpd mode.
"""

import http.client
from typing import Optional, Iterator, Any
from dataclasses import dataclass
import struct


def encode_varint(value: int) -> bytes:
    """Encode an integer as a protobuf varint."""
    parts = []
    while value > 0x7f:
        parts.append((value & 0x7f) | 0x80)
        value >>= 7
    parts.append(value & 0x7f)
    return bytes(parts) if parts else b'\x00'


def decode_varint(data: bytes, pos: int) -> tuple[int, int]:
    """Decode a varint from bytes, return (value, new_position)."""
    result = 0
    shift = 0
    while pos < len(data):
        byte = data[pos]
        result |= (byte & 0x7f) << shift
        pos += 1
        if not (byte & 0x80):
            break
        shift += 7
    return result, pos


def encode_string_field(field_num: int, value: str) -> bytes:
    """Encode a string as a protobuf field."""
    tag = (field_num << 3) | 2  # wire type 2 = length-delimited
    encoded = value.encode('utf-8')
    length = encode_varint(len(encoded))
    return bytes([tag]) + length + encoded


@dataclass
class Column:
    name: str
    type_code: int  # 1=UNKNOWN, 2=LONG, 3=DOUBLE, 4=STRING, 5=BLOB


class QueryResultRow:
    """A row from a query result, with attribute access by column name."""

    def __init__(self, columns: list[str], values: list[Any]):
        self._columns = columns
        self._values = values
        for col, val in zip(columns, values):
            setattr(self, col, val)

    def __repr__(self):
        pairs = [f"{c}={v!r}" for c, v in zip(self._columns, self._values)]
        return f"Row({', '.join(pairs)})"


class TraceProcessorHttp:
    """HTTP client for trace_processor --httpd mode."""

    def __init__(self, host: str = '127.0.0.1', port: int = 9001, timeout: int = 300):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._conn: Optional[http.client.HTTPConnection] = None

    def _get_connection(self) -> http.client.HTTPConnection:
        if self._conn is None:
            self._conn = http.client.HTTPConnection(
                f"{self.host}:{self.port}",
                timeout=self.timeout
            )
        return self._conn

    def close(self):
        if self._conn:
            self._conn.close()
            self._conn = None

    def status(self) -> dict:
        """Get trace_processor status."""
        conn = self._get_connection()
        conn.request('GET', '/status')
        response = conn.getresponse()
        data = response.read()

        # Parse status protobuf (simple extraction)
        result = {'raw': data}
        # Field 1 = loaded_trace_name (string)
        # Field 2 = version (string)
        pos = 0
        while pos < len(data):
            if pos >= len(data):
                break
            tag = data[pos]
            field_num = tag >> 3
            wire_type = tag & 0x7
            pos += 1

            if wire_type == 2:  # length-delimited
                length, pos = decode_varint(data, pos)
                value = data[pos:pos+length]
                pos += length
                if field_num == 1:
                    result['trace_name'] = value.decode('utf-8', errors='replace')
                elif field_num == 2:
                    result['version'] = value.decode('utf-8', errors='replace')
            elif wire_type == 0:  # varint
                value, pos = decode_varint(data, pos)
                if field_num == 3:
                    result['api_version'] = value

        return result

    def query(self, sql: str) -> Iterator[QueryResultRow]:
        """Execute SQL query and yield rows."""
        conn = self._get_connection()

        # Build QueryArgs protobuf
        query_bytes = encode_string_field(1, sql)

        conn.request('POST', '/query', body=query_bytes)
        response = conn.getresponse()
        data = response.read()

        # Parse QueryResult protobuf
        yield from self._parse_query_result(data)

    def _parse_query_result(self, data: bytes) -> Iterator[QueryResultRow]:
        """Parse QueryResult protobuf and yield rows."""
        columns = []
        column_types = []
        batches = []
        error = None

        pos = 0
        while pos < len(data):
            tag = data[pos]
            field_num = tag >> 3
            wire_type = tag & 0x7
            pos += 1

            if wire_type == 2:  # length-delimited
                length, pos = decode_varint(data, pos)
                value = data[pos:pos+length]
                pos += length

                if field_num == 1:  # column_names
                    columns.append(value.decode('utf-8'))
                elif field_num == 5:  # error
                    error = value.decode('utf-8')
                elif field_num == 2:  # statement_with_output
                    pass  # SQL statement echo
                elif field_num == 3:  # batch (CellsBatch)
                    batches.append(value)
            elif wire_type == 0:  # varint
                value, pos = decode_varint(data, pos)
                if field_num == 4:  # column_types (repeated)
                    column_types.append(value)

        if error:
            raise Exception(f"Query error: {error}")

        if not columns:
            return

        # Parse batches
        for batch_data in batches:
            yield from self._parse_batch(batch_data, columns)

    def _parse_batch(self, data: bytes, columns: list[str]) -> Iterator[QueryResultRow]:
        """Parse a CellsBatch protobuf."""
        # CellsBatch fields:
        # 1: varint_cells (repeated sint64, packed)
        # 2: float64_cells (repeated double, packed)
        # 3: blob_cells (repeated bytes)
        # 4: string_cells (string, null-separated)
        # 5: is_last_batch (bool)
        # 6: padding (repeated)
        # 10: cells (repeated CellType enum)

        varint_cells = []
        float64_cells = []
        string_cells = []
        blob_cells = []
        cell_types = []

        pos = 0
        while pos < len(data):
            if pos >= len(data):
                break
            tag = data[pos]
            field_num = tag >> 3
            wire_type = tag & 0x7
            pos += 1

            if wire_type == 2:  # length-delimited
                length, pos = decode_varint(data, pos)
                value = data[pos:pos+length]
                pos += length

                if field_num == 1:  # varint_cells (packed)
                    vpos = 0
                    while vpos < len(value):
                        v, vpos = decode_varint(value, vpos)
                        # Decode zigzag for sint64
                        v = (v >> 1) ^ -(v & 1)
                        varint_cells.append(v)
                elif field_num == 2:  # float64_cells (packed)
                    for i in range(0, len(value), 8):
                        f = struct.unpack('<d', value[i:i+8])[0]
                        float64_cells.append(f)
                elif field_num == 3:  # blob_cells
                    blob_cells.append(value)
                elif field_num == 4:  # string_cells (null-separated)
                    string_cells = value.decode('utf-8', errors='replace').split('\0')
                elif field_num == 10:  # cells (packed enum)
                    vpos = 0
                    while vpos < len(value):
                        v, vpos = decode_varint(value, vpos)
                        cell_types.append(v)
            elif wire_type == 0:  # varint
                value, pos = decode_varint(data, pos)
                if field_num == 10:  # cells (unpacked)
                    cell_types.append(value)

        if not cell_types:
            return

        # Build rows from cells
        num_cols = len(columns)
        varint_idx = 0
        float_idx = 0
        string_idx = 0
        blob_idx = 0

        row_values = []
        for cell_type in cell_types:
            # CellType: 0=NULL, 1=VARINT, 2=FLOAT64, 3=STRING, 4=BLOB
            if cell_type == 0:  # NULL
                row_values.append(None)
            elif cell_type == 1:  # VARINT
                row_values.append(varint_cells[varint_idx] if varint_idx < len(varint_cells) else None)
                varint_idx += 1
            elif cell_type == 2:  # FLOAT64
                row_values.append(float64_cells[float_idx] if float_idx < len(float64_cells) else None)
                float_idx += 1
            elif cell_type == 3:  # STRING
                row_values.append(string_cells[string_idx] if string_idx < len(string_cells) else None)
                string_idx += 1
            elif cell_type == 4:  # BLOB
                row_values.append(blob_cells[blob_idx] if blob_idx < len(blob_cells) else None)
                blob_idx += 1
            else:
                row_values.append(None)

            if len(row_values) == num_cols:
                yield QueryResultRow(columns, row_values)
                row_values = []


def main():
    """Test the HTTP client."""
    import sys

    host = '127.0.0.1'
    port = 9001

    if len(sys.argv) > 1:
        addr = sys.argv[1]
        if ':' in addr:
            host, port = addr.split(':')
            port = int(port)
        else:
            port = int(addr)

    client = TraceProcessorHttp(host, port)

    print(f"Connecting to {host}:{port}...")
    status = client.status()
    print(f"Trace: {status.get('trace_name', 'unknown')}")
    print(f"Version: {status.get('version', 'unknown')}")

    print("\nRunning test query...")
    sql = "SELECT name, COUNT(*) as cnt, SUM(dur)/1e6 as total_ms FROM slice WHERE dur > 0 GROUP BY name ORDER BY total_ms DESC LIMIT 10"

    for row in client.query(sql):
        print(row)

    client.close()
    print("\nDone!")


if __name__ == '__main__':
    main()
