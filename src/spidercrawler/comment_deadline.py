"""Comment deadlines for proposals the committee page still lists as open.

Taken from the committee page's own date column, never from a model. Only the date first seen
is recorded, so the digest says "when first listed": the committee may extend it later.
"""

from spidercrawler.detector import load_known
from spidercrawler.records import RecordStore


def comment_deadlines(records: RecordStore) -> dict[str, str]:
    """The deadline as written, by item id, for items first seen as proposed and still there.

    In any other table the same column means something else (an effective date), or the
    comment period is over.
    """
    return {
        k.item.id: k.item.row_date_literal
        for k in load_known(records).values()
        if k.item.table == k.current_table == "proposed" and k.item.row_date_literal
    }
