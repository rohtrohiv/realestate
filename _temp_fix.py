
import re

p = 'templates/dashboard/market_rent.html'
with open(p, 'r', encoding='utf-8') as f:
    content = f.read()

# Find the showResults function and add markdown table fixer before marked.parse
old_show = "document.getElementById('mr-content').innerHTML = marked.parse(data.result);"
new_show = "document.getElementById('mr-content').innerHTML = marked.parse(fixMarkdownTables(data.result));"

content = content.replace(old_show, new_show)

# Add the fixMarkdownTables function before showResults
fix_fn = """function fixMarkdownTables(md) {
  // Fix AI output where table rows are split across multiple lines
  var lines = md.split('
');
  var result = [];
  var inTable = false;
  var colCount = 0;
  var currentCells = [];

  for (var i = 0; i < lines.length; i++) {
    var line = lines[i].trim();

    // Detect table header row
    if (line.match(/^\|.*\|.*\|/) && !inTable) {
      inTable = true;
      colCount = (line.match(/\|/g) || []).length - 1;
      result.push(lines[i]);
      continue;
    }

    // Detect separator row
    if (inTable && line.match(/^\|[\s-:|]+\|$/)) {
      result.push(lines[i]);
      continue;
    }

    // If in table, check if this line is a complete row
    if (inTable) {
      if (line === '' || (!line.startsWith('|') && !currentCells.length && !line.match(/^[\$\d\w]/))) {
        // End of table
        inTable = false;
        colCount = 0;
        result.push(lines[i]);
        continue;
      }

      // Check if it's a complete table row (has enough pipes)
      var pipeCount = (line.match(/\|/g) || []).length;
      if (pipeCount >= colCount) {
        // Complete row, push as-is
        result.push(lines[i]);
        continue;
      }

      // Incomplete row - collect cells
      var cellText = line.replace(/^\|\s*/, '').replace(/\s*\|\s*$/, '').trim();
      if (cellText) currentCells.push(cellText);

      // If we have enough cells for a row, combine them
      if (currentCells.length >= colCount) {
        result.push('| ' + currentCells.slice(0, colCount).join(' | ') + ' |');
        currentCells = currentCells.slice(colCount);
      }
    } else {
      result.push(lines[i]);
    }
  }

  // Flush remaining cells
  if (currentCells.length > 0) {
    while (currentCells.length < colCount) currentCells.push('');
    result.push('| ' + currentCells.join(' | ') + ' |');
  }

  return result.join('
');
}
"""

# Insert fixMarkdownTables before showResults
content = content.replace('function showResults(data)', fix_fn + 'function showResults(data)')

with open(p, 'w', encoding='utf-8') as f:
    f.write(content)
print('Done - added fixMarkdownTables JS function')
