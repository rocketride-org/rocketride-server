import math
import re
from decimal import Decimal


class Table:
    @staticmethod
    def _excel_column_name(index):
        """Convert 0-based index to Excel-style column name."""
        name = ''
        while True:
            name = chr(index % 26 + ord('A')) + name
            index = index // 26 - 1
            if index < 0:
                break
        return name

    @staticmethod
    def parse_markdown_table(md: str):
        def to_number(val):
            """Convert string to int/float if it prints back unchanged or is a plain decimal such as 2.50."""
            try:
                num = int(val)
            except ValueError:
                try:
                    num = float(val)
                except ValueError:
                    return val
                if not math.isfinite(num):
                    return val
            # A NUMERIC value prints as 2.50 or 3.3333333333333333 (an average); leading zeros (007), exponents (1e3),
            # nan and a decimal past 2**53 (9007199254740993.0 would become another whole number) stay text.
            if str(num) == val:
                return num
            plain_decimal = re.fullmatch(r'-?(?:0|[1-9][0-9]*)\.[0-9]+', val)
            return num if plain_decimal and abs(Decimal(val)) <= 2**53 else val

        lines = [line.strip() for line in md.strip().splitlines() if '|' in line]

        if not lines:
            return [], []

        # Drop only the outer pipes so empty first/last cells are kept; str.split stays linear on long cells.
        rows = [[cell.strip() for cell in line.removeprefix('|').removesuffix('|').split('|')] for line in lines]

        has_header = False
        if len(rows) > 1:
            # Detect header separator row like | --- | --- |
            sep_row = rows[1]
            if all(re.fullmatch(r'-{3,}|:{0,1}-{2,}:{0,1}', col.strip()) for col in sep_row):
                has_header = True

        if has_header:
            # An empty header (the corner cell of a table with row labels) is named by position, with a
            # suffix when a real header already has that name (| |A| would otherwise give two 'A' columns).
            taken = {h for h in rows[0] if h}
            headers = []
            for i, h in enumerate(rows[0]):
                if not h:
                    h = base = Table._excel_column_name(i)
                    n = 2
                    while h in taken:
                        h, n = f'{base}_{n}', n + 1
                    taken.add(h)
                headers.append(h)
            data_rows = rows[2:]
        else:
            data_rows = rows
            col_count = len(rows[0])
            headers = [Table._excel_column_name(i) for i in range(col_count)]

        # Normalize data rows to header column count, then convert types
        col_count = len(headers)
        normalized = []
        for row in data_rows:
            if len(row) < col_count:
                row = row + [''] * (col_count - len(row))
            else:
                row = row[:col_count]
            normalized.append(row)

        items = [[to_number(cell) for cell in row] for row in normalized]

        return headers, items

    @staticmethod
    def generate_markdown_table(data, headers=None, row_numbers=False):
        # Determine column count
        col_count = max(len(row) for row in data) if data else 0

        # Generate headers if not provided
        if headers is None:
            if col_count == 0:
                return ''
            headers = [Table._excel_column_name(i) for i in range(col_count)]

        # Add row numbers if requested
        if row_numbers:
            headers = ['#'] + headers
            data = [[i + 1] + list(row) for i, row in enumerate(data)]

        # Normalize rows (fill missing with "")
        normalized_data = []
        for row in data:
            row = list(row)
            if len(row) < len(headers):
                row += [''] * (len(headers) - len(row))
            normalized_data.append(row)

        # Convert all cells to strings WITHOUT padding
        str_rows = [[str(cell) for cell in row] for row in [headers] + normalized_data]

        # Build lines WITHOUT padding
        def format_row(row):
            return '|' + '|'.join(str(cell) for cell in row) + '|'

        lines = [format_row(str_rows[0])]

        # Fixed minimal separator (3 dashes) per column, no padding
        separator = '|' + '|'.join('---' for _ in headers) + '|'
        lines.append(separator)

        for row in str_rows[1:]:
            lines.append(format_row(row))

        return '\n'.join(lines)
