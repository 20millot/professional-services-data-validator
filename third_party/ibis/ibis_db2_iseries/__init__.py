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
import re
import uuid
from typing import Any, Dict, Iterable, Optional, Tuple

import ibis.expr.datatypes as dt
import ibis.expr.schema as sch
import pyodbc
import sqlalchemy as sa

from data_validation import util
from third_party.ibis.ibis_addon.api import (
    cache_generator_results,
    dvt_handle_failed_column_type_inference,
)
from third_party.ibis.ibis_db2 import Backend as Db2Backend, FOR_BIT_DATA_MAP
from third_party.ibis.ibis_db2_iseries.compiler import Db2ISeriesCompiler


def _catalog_name(name: str) -> str:
    return name.upper() if name.islower() else name


def _odbc_connection_string(host, dsn, user, password, database, driver, options):
    if bool(host) == bool(dsn):
        raise ValueError("Specify exactly one of host or dsn for DB2_ISERIES")
    if not isinstance(options, dict):
        raise ValueError("DB2_ISERIES connect_args must be a JSON object")
    attributes = (
        {"DSN": dsn}
        if dsn
        else {
            "DRIVER": driver or "IBM i Access ODBC Driver",
            "SYSTEM": host,
        }
    )
    if dsn and driver:
        raise ValueError("odbc_driver cannot be used with dsn")
    for key, value in (("UID", user), ("PWD", password), ("DATABASE", database)):
        if value is not None:
            attributes[key] = value
    reserved = {
        "DSN",
        "DRIVER",
        "SYSTEM",
        "UID",
        "PWD",
        "DATABASE",
        "USERID",
        "PASSWORD",
    }
    for key, value in options.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", key):
            raise ValueError("Invalid IBM i ODBC connection keyword")
        if key.upper() in reserved:
            raise ValueError(f"Specify {key} using its dedicated connection field")
        if not isinstance(value, (str, int, float, bool)):
            raise ValueError(f"ODBC connection keyword {key} must have a scalar value")
        attributes[key] = value
    return ";".join(
        f"{key}={{{str(value).replace('}', '}}')}}}"
        for key, value in attributes.items()
    )


def _cursor_type(column):
    python_type = column[1]
    types = {
        str: dt.String,
        int: dt.Int64,
        float: dt.Float64,
        bool: dt.Boolean,
        bytes: dt.Binary,
        bytearray: dt.Binary,
        datetime.date: dt.Date,
        datetime.time: dt.Time,
        datetime.datetime: dt.Timestamp,
        uuid.UUID: dt.UUID,
    }
    if python_type is decimal.Decimal:
        precision, scale = column[4:6]
        return (
            dt.Decimal(precision, scale)
            if precision is not None and scale is not None
            else dt.Decimal()
        )
    if python_type not in types:
        raise NotImplementedError(
            f"IBM i ODBC cursor type {python_type!r} is not supported"
        )
    return types[python_type]()


class Backend(Db2Backend):
    name = "db2_iseries"
    compiler = Db2ISeriesCompiler
    char_datatype = "CHAR"
    for_bit_data_codepage = 65535
    raw_column_metadata_sql = """
        SELECT COLUMN_NAME, DATA_TYPE, LENGTH, NUMERIC_SCALE, IS_NULLABLE, CCSID
        FROM QSYS2.SYSCOLUMNS
        WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ?
        ORDER BY ORDINAL_POSITION"""

    def do_connect(
        self,
        host: Optional[str] = None,
        dsn: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
        database: Optional[str] = None,
        odbc_driver: Optional[str] = None,
        connect_args: Optional[Dict[str, Any]] = None,
    ) -> None:
        connection_string = _odbc_connection_string(
            host,
            dsn,
            user,
            password,
            database,
            odbc_driver,
            {} if connect_args is None else connect_args,
        )
        engine = sa.create_engine(
            "db2+pyodbc400://",
            creator=lambda: pyodbc.connect(connection_string),
            poolclass=sa.pool.StaticPool,
            pool_pre_ping=True,
        )
        engine.dialect.get_foreign_keys = lambda *args, **kwargs: []
        self.database_name = database
        self.url = engine.url
        super(Db2Backend, self).do_connect(engine)

    def _handle_failed_column_type_inference(self, table, nulltype_cols):
        return dvt_handle_failed_column_type_inference(self, table, nulltype_cols)

    def list_databases(self) -> list:
        with self.begin() as con:
            result = con.exec_driver_sql(
                "SELECT SCHEMA_NAME FROM QSYS2.SYSSCHEMAS ORDER BY SCHEMA_NAME"
            )
            return [
                self.con.dialect._reflector.normalize_name(row[0].rstrip())
                for row in result.cursor.fetchall()
            ]

    def _list_ibmi_tables(self, like=None, database=None, include_views=False):
        types = "'T', 'P', 'M', 'V', 'L', 'A'" if include_views else "'T', 'P', 'M'"
        schema_clause = (
            "TABLE_SCHEMA = ?" if database else "TABLE_SCHEMA = CURRENT SCHEMA"
        )
        sql = (
            "SELECT TABLE_NAME FROM QSYS2.SYSTABLES "
            f"WHERE {schema_clause} AND TABLE_TYPE IN ({types}) ORDER BY TABLE_NAME"
        )
        with self.begin() as con:
            params = (_catalog_name(database),) if database else ()
            rows = con.exec_driver_sql(sql, params).cursor.fetchall()
            names = [self.con.dialect._reflector.normalize_name(row[0]) for row in rows]
        return self._filter_with_like(names, like)

    def dvt_list_tables(self, like=None, database=None):
        return self._list_ibmi_tables(like, database)

    def list_tables(self, like=None, database=None):
        return self._list_ibmi_tables(like, database, include_views=True)

    def _metadata(self, query) -> Iterable[Tuple[str, dt.DataType]]:
        if re.search(r"^\s*(SELECT|WITH|VALUES)\b", query, flags=re.IGNORECASE):
            query = f"({query})"
        with self.begin() as con:
            result = con.exec_driver_sql(
                f"SELECT * FROM {query} t0 FETCH FIRST 0 ROWS ONLY"
            )
            yield from (
                (column[0].lower(), _cursor_type(column))
                for column in result.cursor.description
            )

    def _get_schema_using_query(self, query):
        return sch.Schema.from_tuples(self._metadata(f"({query})"))

    def list_primary_key_columns(self, database: str, table: str) -> list:
        sql = """
            SELECT k.COLUMN_NAME
            FROM QSYS2.SYSKEYCST k
            JOIN QSYS2.SYSCST c
              ON k.CONSTRAINT_SCHEMA = c.CONSTRAINT_SCHEMA
             AND k.CONSTRAINT_NAME = c.CONSTRAINT_NAME
             AND k.TABLE_SCHEMA = c.TABLE_SCHEMA
             AND k.TABLE_NAME = c.TABLE_NAME
            WHERE k.TABLE_SCHEMA = ? AND k.TABLE_NAME = ?
              AND c.CONSTRAINT_TYPE = 'PRIMARY KEY'
            ORDER BY k.ORDINAL_POSITION"""
        with self.begin() as con:
            result = con.exec_driver_sql(
                sql, (_catalog_name(database), _catalog_name(table))
            )
            return [row[0] for row in result.cursor.fetchall()]

    @cache_generator_results
    def raw_column_metadata(
        self, database: str = None, table: str = None, query: str = None
    ) -> Iterable[Tuple]:
        if not ((database and table) or query):
            raise ValueError("A schema and table, or a query, are required")
        temp_view_name = None
        with self.begin() as con:
            if query:
                temp_view_name = util.dvt_temp_object_name().upper()
                con.exec_driver_sql(
                    f"CREATE VIEW {temp_view_name} AS SELECT * FROM ({query}) t0"
                )
                try:
                    schema = (
                        con.exec_driver_sql(
                            "SELECT CURRENT SCHEMA FROM SYSIBM.SYSDUMMY1"
                        )
                        .cursor.fetchone()[0]
                        .strip()
                    )
                    result = con.exec_driver_sql(
                        self.raw_column_metadata_sql, (schema, temp_view_name)
                    )
                    rows = result.cursor.fetchall()
                finally:
                    con.exec_driver_sql(f"DROP VIEW {temp_view_name}")
            else:
                result = con.exec_driver_sql(
                    self.raw_column_metadata_sql,
                    (_catalog_name(database), _catalog_name(table)),
                )
                rows = result.cursor.fetchall()
        if not rows:
            raise ValueError("No IBM i column metadata found for the table or query")
        for colname, typename, length, scale, nullable, ccsid in rows:
            if typename.upper() == "DECFLOAT":
                raise NotImplementedError(
                    "IBM i DECFLOAT columns are not supported without loss of precision"
                )
            if (
                ccsid == self.for_bit_data_codepage
                and typename.upper() in FOR_BIT_DATA_MAP
            ):
                typename = FOR_BIT_DATA_MAP[typename.upper()]
            yield (colname, typename, length, length, length, scale, nullable)
