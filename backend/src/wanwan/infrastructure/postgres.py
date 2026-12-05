from psycopg_pool import ConnectionPool


def create_pool(connection_string: str) -> ConnectionPool:
    return ConnectionPool(
        connection_string,
        kwargs={"connect_timeout": 5, "options": "-c statement_timeout=5000"},
        open=False,
        min_size=1,
        max_size=4,
        max_waiting=16,
        max_idle=60,
        timeout=5,
        num_workers=2,
    )
