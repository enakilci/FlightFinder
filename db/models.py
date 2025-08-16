# db/models.py
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy import Column, Integer, String, DateTime, Float, JSON, ForeignKey, func, UniqueConstraint
from sqlalchemy.orm import relationship

Base = declarative_base()

class Search(Base):
    __tablename__ = "searches"
    id = Column(Integer, primary_key=True)
    origin = Column(String, index=True)
    date_from = Column(String)
    date_to = Column(String)
    adults = Column(Integer)
    created_at = Column(DateTime, server_default=func.now())
    offers = relationship("Offer", back_populates="search")

class Offer(Base):
    __tablename__ = "offers"
    id = Column(Integer, primary_key=True)
    search_id = Column(Integer, ForeignKey("searches.id"))
    provider = Column(String)
    destination = Column(String, index=True)
    price = Column(Float)
    currency = Column(String)
    itineraries = Column(JSON)
    deeplink = Column(String)
    search = relationship("Search", back_populates="offers")

class AggregatedFare(Base):
    """
    Stores aggregated fare data, typically the minimum price for a given
    origin, destination, and provider from a specific search run.
    """
    __tablename__ = "aggregated_fares"
    id = Column(Integer, primary_key=True)
    origin = Column(String, index=True)
    destination = Column(String, index=True)
    date = Column(DateTime, index=True) # The date the aggregation was performed
    min_price = Column(Float)
    currency = Column(String)
    provider = Column(String)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    def __repr__(self):
        return (
            f"<AggregatedFare(origin='{self.origin}', destination='{self.destination}', "
            f"min_price={self.min_price}, provider='{self.provider}')>"
        )


class DailyDestinationAggregate(Base):
    __tablename__ = "daily_destination_aggregates"
    id = Column(Integer, primary_key=True)
    origin = Column(String, index=True)
    destination = Column(String, index=True)
    departure_date = Column(DateTime, index=True)
    cheapest_price = Column(Float)
    currency = Column(String)
    provider = Column(String)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint("origin", "destination", "departure_date", name="uq_origin_dest_date"),
    )
