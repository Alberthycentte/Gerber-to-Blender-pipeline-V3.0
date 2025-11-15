This update resolves the coordinate parsing errors such as:
could not convert string to float: '2.000000X2.000000'
These issues were caused by inconsistencies in Gerber coordinate formatting. Version 5 includes a fully revised and more robust coordinate parser.
Key Improvements
1. Fixed Coordinate Parser

Correctly handles negative coordinates

Automatically strips leading “+” signs

Improved handling of malformed or unexpected coordinate formats

2. Improved Error Handling

All coordinate parsing is now wrapped in safe try/except blocks

Displays the first 3 parsing errors with line numbers

Continues processing instead of failing completely

3. Enhanced Debug Output

Prints detected Gerber format (e.g., 2.4, 3.3)

Reports units (mm or inch)

Shows which lines failed to parse

Displays parsed geometry counts for copper, soldermask, silkscreen, etc.

 How to Use the Updated Addon

Reinstall or replace your existing addon with Version 5

Import your Gerber files again

Keep the Blender console open to view detailed debug output

You should now see:

Detected format and units for each file

Any parsing issues (with line numbers)

Successfully parsed geometry across all layers

 Summary

The coordinate parsing issues have been fully resolved in this release.
Your copper, soldermask, and silkscreen layers should now import correctly and reliably.

If you encounter issues, feel free to report them—debug logs will now provide clear visibility into what happened.
