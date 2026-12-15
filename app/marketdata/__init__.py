"""Market data store: 1-minute and daily candles shared with the analysis service.

* :mod:`~app.marketdata.calendar`  IST session times and date helpers.
* :mod:`~app.marketdata.ranges`    Splitting date ranges into Kite-sized requests.
* :mod:`~app.marketdata.store`     Reading and writing candles and coverage.
* :mod:`~app.marketdata.backfill`  The historical download queue and its worker.
* :mod:`~app.marketdata.bars`      Turning live ticks into 1-minute candles.
* :mod:`~app.marketdata.feed`      The single KiteTicker connection that feeds them.
* :mod:`~app.marketdata.supervisor` Starts/stops the feed and runs the daily jobs.
"""
