"""China mainland holiday and make-up workday schedules from State Council notices."""

from datetime import date, timedelta


SOURCES = {
    2024: "https://app.www.gov.cn/govdata/gov/202310/25/508678/article.html",
    2025: "https://www.forestry.gov.cn/c/www/szxx/594663.jhtml",
    2026: "https://www.beijing.gov.cn/cs/gncs/zcwj/202603/t20260327_4568275.html",
    2027: "https://chinajob.mohrss.gov.cn/h5/c/2026-11-09/635850.shtml",
}

# Each period is inclusive. Adjacent weekends outside stated periods use the
# ordinary weekly schedule. Company-specific exceptions are applied by risk.py.
_HOLIDAY_PERIODS = {
    2024: (("01-01", "01-01"), ("02-10", "02-17"), ("04-04", "04-06"),
           ("05-01", "05-05"), ("06-10", "06-10"), ("09-15", "09-17"), ("10-01", "10-07")),
    2025: (("01-01", "01-01"), ("01-28", "02-04"), ("04-04", "04-06"),
           ("05-01", "05-05"), ("05-31", "06-02"), ("10-01", "10-08")),
    2026: (("01-01", "01-03"), ("02-15", "02-23"), ("04-04", "04-06"),
           ("05-01", "05-05"), ("06-19", "06-21"), ("09-25", "09-27"), ("10-01", "10-07")),
    2027: (("01-01", "01-03"), ("02-05", "02-13"), ("04-03", "04-05"),
           ("05-01", "05-05"), ("06-09", "06-09"), ("09-15", "09-15"), ("10-01", "10-07")),
}

_MAKEUP_DAYS = {
    2024: ("02-04", "02-18", "04-07", "04-28", "05-11", "09-14", "09-29", "10-12"),
    2025: ("01-26", "02-08", "04-27", "09-28", "10-11"),
    2026: ("01-04", "02-14", "02-28", "05-09", "09-20", "10-10"),
    2027: ("01-31", "02-14", "05-08", "09-26", "10-09"),
}


def _period_dates(year, bounds):
    start, end = (date.fromisoformat(f"{year}-{value}") for value in bounds)
    return (start + timedelta(days=offset) for offset in range((end - start).days + 1))


_HOLIDAYS = {
    year: frozenset(day for period in periods for day in _period_dates(year, period))
    for year, periods in _HOLIDAY_PERIODS.items()
}
_WORKDAYS = {
    year: frozenset(date.fromisoformat(f"{year}-{day}") for day in days)
    for year, days in _MAKEUP_DAYS.items()
}


def exception_for(day):
    """Return an official 'holiday' or 'workday' exception, if one exists."""
    if day in _HOLIDAYS.get(day.year, ()):
        return "holiday"
    if day in _WORKDAYS.get(day.year, ()):
        return "workday"
    return None
