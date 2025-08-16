# jobs/aggregate_fares.py
import asyncio
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from db.models import Offer, AggregatedFare

async def recompute_aggregates(session: AsyncSession):
    """
    Aggregate cheapest daily fare per origin/destination.
    """
    # fetch cheapest grouped by origin, destination, date
    result = await session.execute(
        select(
            Offer.destination,
            Offer.provider,
            Offer.search_id,
            func.min(Offer.price).label("min_price"),
            func.max(Offer.currency).label("currency")
        )
        .group_by(Offer.destination, Offer.provider, Offer.search_id)
    )

    rows = result.fetchall()

    # wipe and insert new
    await session.execute("TRUNCATE aggregated_fares")
    for row in rows:
        agg = AggregatedFare(
            origin="HAM",  # fixed for now
            destination=row.destination,
            date=func.now(),  # replace with actual search date if stored
            min_price=row.min_price,
            currency=row.currency,
            provider=row.provider,
        )
        session.add(agg)

    await session.commit()