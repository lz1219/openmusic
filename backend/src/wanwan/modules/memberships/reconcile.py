import argparse
import os
import sys
from uuid import UUID

from psycopg import Error
from psycopg_pool import PoolTimeout

from wanwan.infrastructure.postgres import create_pool
from wanwan.modules.memberships.operations import MembershipOperations, OperationError


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Record the independently verified Meting outcome of a pending membership operation"
    )
    parser.add_argument("operation_id", type=UUID)
    parser.add_argument("outcome", choices=("succeeded", "rejected"))
    parser.add_argument(
        "--remote-reference",
        help="Confirmed Meting contribution ID for a successful share",
    )
    args = parser.parse_args()
    url = os.environ.get("WANWAN_DATABASE_URL", "")
    if not url:
        parser.error("WANWAN_DATABASE_URL is required")
    if args.remote_reference is not None and not 0 < len(args.remote_reference) <= 256:
        parser.error("Remote contribution reference length is invalid")
    try:
        with create_pool(url) as pool:
            MembershipOperations(pool).finish(
                args.operation_id, args.outcome, args.remote_reference, reconciled=True
            )
    except OperationError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (Error, PoolTimeout):
        print("Unable to record membership reconciliation", file=sys.stderr)
        return 1
    print("Membership reconciliation recorded")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
