import argparse
import hashlib
import sys

from botocore.exceptions import BotoCoreError, ClientError
from psycopg import Error as DatabaseError

from app.config import settings
from app.db import connect
from app.storage import delete_object, get_bytes, s3


class LossSimulationError(Exception):
    """The requested object cannot be safely deleted for the lab."""


def simulate_loss(original_key: str) -> None:
    original_prefix = f"originals/{settings.run_id}/"
    if not original_key.startswith(original_prefix) or original_key == original_prefix:
        raise LossSimulationError("Choose an original object key in the current run.")

    with connect() as conn, conn.cursor() as cur:
        # Keep the verified catalogue/job records stable until the exact deletion completes.
        cur.execute(
            "SELECT f.file_id, f.original_name, f.backup_key, f.sha256, f.size_bytes "
            "FROM files f JOIN backup_jobs j ON j.file_id = f.file_id "
            "WHERE f.run_id = %s AND f.original_key = %s AND j.status = 'VERIFIED' "
            "LIMIT 2 FOR UPDATE OF f, j",
            (settings.run_id, original_key),
        )
        rows = cur.fetchall()
        if len(rows) != 1:
            raise LossSimulationError(
                "The exact original key must match one catalogue record with a VERIFIED backup."
            )

        row = rows[0]
        expected_backup_key = (
            f"backups/{settings.run_id}/{row['file_id']}/{row['original_name']}"
        )
        if row["backup_key"] != expected_backup_key:
            raise LossSimulationError("The catalogue backup key is outside this file's backup namespace.")

        backup_bytes = get_bytes(expected_backup_key)
        if (
            len(backup_bytes) != row["size_bytes"]
            or hashlib.sha256(backup_bytes).hexdigest() != row["sha256"]
        ):
            raise LossSimulationError("Backup bytes do not match the catalogue. The original was retained.")

        # Avoid adding another delete marker if a versioned original is already absent.
        try:
            s3.head_object(Bucket=settings.s3_bucket, Key=original_key)
        except ClientError as exc:
            if exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 404:
                raise LossSimulationError("The original object is already absent.") from exc
            raise

        delete_object(original_key)


def main() -> int:
    parser = argparse.ArgumentParser(description="Delete a lab original after verifying its backup.")
    parser.add_argument("original_key")
    args = parser.parse_args()

    try:
        simulate_loss(args.original_key)
    except LossSimulationError as exc:
        print(f"Loss simulation refused: {exc}", file=sys.stderr)
        return 1
    except (BotoCoreError, ClientError, DatabaseError):
        print("Loss simulation could not confirm the result from the database or object store.",
              file=sys.stderr)
        return 1

    print(f"Deleted original object for the recovery exercise: {args.original_key!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
