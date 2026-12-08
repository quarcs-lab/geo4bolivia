-- Every Markdown table goes in a box that scrolls sideways (.g4-table-scroll in g4-common.scss),
-- so a table wider than a phone's screen scrolls by itself instead of widening the whole page.
-- Cell outputs (pandas, Great Tables) are raw HTML, which Quarto already puts in a scrolling box.
function Table(tbl)
  return pandoc.Div({ tbl }, pandoc.Attr("", { "g4-table-scroll" }))
end
