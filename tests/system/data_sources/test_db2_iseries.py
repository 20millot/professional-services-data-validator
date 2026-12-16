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

import os
import hashlib

import pytest

from data_validation import clients, consts


@pytest.mark.skipif(
    not all(
        os.getenv(name)
        for name in ("DB2_ISERIES_HOST", "DB2_ISERIES_SCHEMA", "DB2_ISERIES_TABLE")
    ),
    reason="IBM i connection and test table are not configured",
)
def test_ibmi_connection_table_and_metadata():
    config = {
        consts.SOURCE_TYPE: consts.SOURCE_TYPE_DB2_ISERIES,
        "host": os.environ["DB2_ISERIES_HOST"],
        "user": os.getenv("DB2_ISERIES_USER"),
        "password": os.getenv("DB2_ISERIES_PASSWORD"),
    }
    client = clients.get_data_client(config, verify_connection=True)
    schema = os.environ["DB2_ISERIES_SCHEMA"]
    table = os.environ["DB2_ISERIES_TABLE"]
    assert list(client.raw_column_metadata(schema, table))
    expression = clients.get_ibis_table(client, schema, table)
    assert expression.schema().names
    expression.limit(1).execute()
    client.list_primary_key_columns(schema, table)

    with client.begin() as con:
        for value in ("abc", "Café"):
            result = con.exec_driver_sql(
                "SELECT HEX(HASH_SHA256(CAST(? AS CLOB(2G) CCSID 1208))) "
                "FROM SYSIBM.SYSDUMMY1",
                (value,),
            ).scalar()
            assert result.lower() == hashlib.sha256(value.encode("utf-8")).hexdigest()
