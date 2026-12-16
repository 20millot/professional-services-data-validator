# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import datetime
import decimal
from unittest import mock

import ibis
import ibis.expr.datatypes as dt
import ibis.expr.operations as ops
import pytest
import sqlalchemy as sa

pytest.importorskip("ibm_db_sa")
pytest.importorskip("ibm_db_dbi")
pytest.importorskip("pyodbc")

from data_validation import cli_tools, clients, consts  # noqa: E402
import third_party.ibis.ibis_addon.operations  # noqa: E402,F401
from third_party.ibis.ibis_db2_iseries import (  # noqa: E402
    Backend,
    _cursor_type,
    _odbc_connection_string,
)
from third_party.ibis.ibis_db2_iseries.api import db2_iseries_connect  # noqa: E402


def test_cli_connection_config():
    parser = cli_tools.configure_arg_parser()
    args = parser.parse_args(
        [
            "connections",
            "add",
            "-c",
            "ibmi",
            "DB2_ISERIES",
            "--host=ibmi.example",
            "--user=user",
            '--connect-args={"SSL":"1"}',
        ]
    )
    config = cli_tools.get_connection_config_from_args(args)
    assert config[consts.SOURCE_TYPE] == consts.SOURCE_TYPE_DB2_ISERIES
    assert config["host"] == "ibmi.example"
    assert config["connect_args"] == '{"SSL":"1"}'
    assert clients.CLIENT_LOOKUP[consts.SOURCE_TYPE_DB2_ISERIES] is db2_iseries_connect


def test_host_connection_escapes_values_and_uses_ibmi_dialect():
    backend = db2_iseries_connect(
        host="ibmi",
        user="a;user",
        password="p}ass;word",
        connect_args='{"SSL":"1","DBQ":"O\'BRIEN"}',
    )
    assert clients.is_sqlalchemy_backend(backend)
    assert backend.con.dialect.__class__.__name__ == "AS400Dialect_pyodbc"
    with mock.patch("third_party.ibis.ibis_db2_iseries.pyodbc.connect") as connect:
        backend.con.pool._creator()
    assert connect.call_args.args[0] == (
        "DRIVER={IBM i Access ODBC Driver};SYSTEM={ibmi};UID={a;user};"
        "PWD={p}}ass;word};SSL={1};DBQ={O'BRIEN}"
    )
    assert "p}ass" not in str(backend.find_db())


def test_dsn_connection_and_invalid_options():
    assert (
        _odbc_connection_string(None, "mydsn", None, None, None, None, {})
        == "DSN={mydsn}"
    )
    for host, dsn, driver, options in [
        (None, None, None, {}),
        ("host", "dsn", None, {}),
        (None, "dsn", "driver", {}),
        ("host", None, None, {"PWD": "override"}),
        ("host", None, None, {"UID;PWD": "override"}),
        ("host", None, None, {"SSL": ["1"]}),
        ("host", None, None, []),
    ]:
        with pytest.raises(ValueError):
            _odbc_connection_string(host, dsn, None, None, None, driver, options)


@pytest.mark.parametrize(
    "column, expected",
    [
        (("ID", int, None, None, None, None, True), dt.int64),
        (("AMT", decimal.Decimal, None, None, 12, 3, True), dt.Decimal(12, 3)),
        (("DT", datetime.datetime, None, None, None, None, True), dt.timestamp),
        (("DATA", bytes, None, None, None, None, True), dt.binary),
    ],
)
def test_odbc_cursor_type(column, expected):
    assert _cursor_type(column) == expected


def test_unknown_cursor_type_fails_explicitly():
    with pytest.raises(NotImplementedError):
        _cursor_type(("x", complex, None, None, None, None, None))


def test_table_metadata_and_primary_keys_use_ibmi_catalogs_and_case():
    backend = Backend()
    with mock.patch.object(backend, "begin") as begin:
        execute = begin.return_value.__enter__.return_value.exec_driver_sql
        execute.return_value.cursor.fetchall.return_value = [
            ("COL1", "CHAR", 10, None, "Y", 37),
            ("BINARYCOL", "VARCHAR", 8, None, "N", 65535),
        ]
        rows = list(backend.raw_column_metadata("MySchema", "ordinary"))
        assert rows == [
            ("COL1", "CHAR", 10, 10, 10, None, "Y"),
            ("BINARYCOL", "VARCHAR_FOR_BIT_DATA", 8, 8, 8, None, "N"),
        ]
        assert execute.call_args.args[1] == ("MySchema", "ORDINARY")
        assert "QSYS2.SYSCOLUMNS" in execute.call_args.args[0]
        execute.return_value.cursor.fetchall.return_value = [("FIRST",), ("SECOND",)]
        assert backend.list_primary_key_columns("mylib", "MyTable") == [
            "FIRST",
            "SECOND",
        ]
        assert execute.call_args.args[1] == ("MYLIB", "MyTable")
        assert "QSYS2.SYSKEYCST" in execute.call_args.args[0]
        assert "PRIMARY KEY" in execute.call_args.args[0]


def test_query_metadata_drops_view_even_if_catalog_lookup_fails():
    backend = Backend()
    with mock.patch.object(backend, "begin") as begin, mock.patch(
        "third_party.ibis.ibis_db2_iseries.util.dvt_temp_object_name",
        return_value="dvt_temp_123",
    ):
        execute = begin.return_value.__enter__.return_value.exec_driver_sql
        schema_result = mock.Mock()
        schema_result.cursor.fetchone.return_value = ("MYLIB ",)
        execute.side_effect = [
            mock.Mock(),
            schema_result,
            RuntimeError("catalog error"),
            mock.Mock(),
        ]
        with pytest.raises(RuntimeError, match="catalog error"):
            list(backend.raw_column_metadata(query="SELECT ID FROM MYLIB.T1"))
        assert execute.call_args_list[-1].args[0] == "DROP VIEW DVT_TEMP_123"


def test_missing_catalog_metadata_fails_explicitly():
    backend = Backend()
    with mock.patch.object(backend, "begin") as begin:
        execute = begin.return_value.__enter__.return_value.exec_driver_sql
        execute.return_value.cursor.fetchall.return_value = []
        with pytest.raises(ValueError, match="No IBM i column metadata"):
            list(backend.raw_column_metadata("MYLIB", "MISSING"))


def test_decfloat_is_not_silently_reflected_as_float():
    backend = Backend()
    with mock.patch.object(backend, "begin") as begin:
        execute = begin.return_value.__enter__.return_value.exec_driver_sql
        execute.return_value.cursor.fetchall.return_value = [
            ("PRICE", "DECFLOAT", 16, None, "Y", None)
        ]
        with pytest.raises(NotImplementedError, match="DECFLOAT"):
            list(backend.raw_column_metadata("MYLIB", "PRICES"))


def test_query_cursor_metadata_uses_ibmi_fetch_syntax():
    backend = Backend()
    with mock.patch.object(backend, "begin") as begin:
        execute = begin.return_value.__enter__.return_value.exec_driver_sql
        execute.return_value.cursor.description = [
            ("ID", int, None, None, None, None, True)
        ]
        assert list(backend._metadata("SELECT ID FROM T")) == [("id", dt.int64)]
        assert execute.call_args.args[0] == (
            "SELECT * FROM (SELECT ID FROM T) t0 FETCH FIRST 0 ROWS ONLY"
        )
        backend._get_schema_using_query("/* comment */ SELECT ID FROM T")
        assert execute.call_args.args[0] == (
            "SELECT * FROM (/* comment */ SELECT ID FROM T) t0 FETCH FIRST 0 ROWS ONLY"
        )


def test_discovery_includes_ibmi_physical_files_and_q_libraries():
    backend = db2_iseries_connect(host="ibmi")
    with mock.patch.object(backend, "begin") as begin:
        execute = begin.return_value.__enter__.return_value.exec_driver_sql
        execute.return_value.cursor.fetchall.return_value = [("QDATA",)]
        assert backend.list_databases() == ["qdata"]
        assert "QSYS2.SYSSCHEMAS" in execute.call_args.args[0]
        execute.return_value.cursor.fetchall.return_value = [
            ("PHYSICAL",),
            ("SQLTABLE",),
        ]
        assert backend.dvt_list_tables(database="qdata") == ["physical", "sqltable"]
        sql, params = execute.call_args.args
        assert "'P'" in sql and "'V'" not in sql
        assert params == ("QDATA",)
        backend.list_tables(database="qdata")
        assert "'V'" in execute.call_args.args[0]
        assert "'L'" in execute.call_args.args[0]


def test_bound_hash_compiles_to_sha256_of_utf8_and_preserves_luw():
    backend = db2_iseries_connect(host="ibmi")
    table = ops.DatabaseTable(
        name="T", schema=ibis.schema({"s": "string"}), source=backend
    ).to_expr()
    sqla_table = sa.table("T", sa.column("s", sa.String))
    with mock.patch.object(backend, "_get_sqla_table", return_value=sqla_table):
        sql = str(
            table.s.hashbytes(how="sha256")
            .name("h")
            .compile()
            .compile(
                dialect=backend.con.dialect, compile_kwargs={"literal_binds": True}
            )
        ).lower()
    assert "lower(hex(hash_sha256(cast(" in sql
    assert "as clob(2g) ccsid 1208" in sql
    assert "hash(" not in sql
    from third_party.ibis.ibis_db2.compiler import Db2ExprTranslator
    from third_party.ibis.ibis_db2.registry import sa_format_hashbytes_db2

    assert Db2ExprTranslator._registry[ops.HashBytes] is sa_format_hashbytes_db2
