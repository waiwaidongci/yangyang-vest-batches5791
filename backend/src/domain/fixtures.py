"""A morning return rush and an afternoon class at Beilan Maritime Training Hall."""

from .spec import COLUMNS


def demo_rows() -> list[dict[str, str]]:
    samples = (
        ("VEST-AM-01", 480, 595, 18, 50, 8, "standard"),
        ("VEST-AM-02", 480, 600, 20, 55, 9, "standard"),
        ("VEST-AM-03", 485, 595, 22, 52, 9, "standard"),
        ("VEST-AM-04", 481, 600, 18, 48, 6, "airflow"),
        ("VEST-WET-01", 490, 700, 82, 190, 7, "airflow"),
        ("VEST-WET-02", 492, 750, 85, 200, 5, "airflow"),
        ("VEST-WET-03", 495, 750, 78, 180, 10, "standard"),
        ("VEST-WET-04", 494, 735, 80, 185, 13, "airflow"),
        ("VEST-PM-01", 780, 950, 50, 105, 11, "standard"),
        ("VEST-PM-02", 780, 965, 46, 110, 7, "standard"),
        ("VEST-PM-03", 790, 970, 48, 100, 9, "standard"),
        ("VEST-PM-04", 785, 950, 53, 108, 9, "airflow"),
    )
    return [dict(zip(COLUMNS, map(str, sample), strict=True)) for sample in samples]
