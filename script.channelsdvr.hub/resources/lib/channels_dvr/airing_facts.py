"""Small, consistent display policy for optional Channels airing metadata."""
from .pass_browser import display_text
from .ui_text import text


def _names(values, strings):
    return ', '.join(name for item in values if (name := display_text(item, 80, strings)))


def subtitle_line(facts, strings):
    parts = []
    if facts.season is not None and facts.episode is not None:
        parts.append(text(strings, 'airing_fact_episode', season=facts.season, episode=facts.episode))
    elif facts.release_year is not None:
        parts.append(str(facts.release_year))
    if facts.genres:
        genre = display_text(facts.genres[0], 48, strings)
        if genre:
            parts.append(genre)
    return ' · '.join(parts)


def detail_lines(facts, strings, *, description=False):
    lines = []
    if description:
        summary = display_text(facts.description, 2000, strings)
        if summary:
            lines.append(summary)
    if facts.release_year is not None:
        lines.append(text(strings, 'airing_fact_year', value=facts.release_year))
    if not description and facts.season is not None and facts.episode is not None:
        lines.append(text(strings, 'airing_fact_episode', season=facts.season, episode=facts.episode))
    for name, values in (('genres', facts.genres), ('cast', facts.cast), ('directors', facts.directors)):
        if label := _names(values, strings):
            lines.append(text(strings, f'airing_fact_{name}', value=label))
    return '\n'.join(lines)
