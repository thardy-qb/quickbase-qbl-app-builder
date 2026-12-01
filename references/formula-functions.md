# Quickbase formula functions


These are the 137 functions Quickbase formulas have. **A function not listed here does not exist**, under any capitalisation, and the build refuses a formula that calls one (`FML004`). Names are case-insensitive; write them as shown.

Quickbase saves a formula without reading it. A formula with a wrong function, a wrong argument type or broken syntax deploys cleanly and fails the first time a record shows it, so the build checks every formula body and refuses one that would fail.

## Rules that catch most mistakes

- Text in **double quotes**. Single quotes only *inside* a double-quoted value (`"{6.EX.'Open'}"`).
- Join text with `&`, never `+`. `&` converts numbers, dates and Booleans for you.
- Compare with `=`, `<>` or `!=`. Logic is `and`, `or`, `not` - never `&&`, `||`, `!`.
- `^` for powers and `Mod(x, y)` for remainders; there is no `**` or `%`.
- No ternary `? :`; use `If(cond, a, b)`. `If` takes any number of condition/result pairs, so there is no `IFS` or `ElseIf`. Every result of an `If` or `Case` must be one type.
- Comments are `//` to the end of the line. `/* */` is not valid.
- Variables: `var number total = [Qty] * [Price];` then use `$total`. The type is required: `bool`, `date`, `datetime`, `duration`, `number`, `recordlist`, `text`, `textlist`, `timeofday`, `user`, `userlist`, `workdate`.
- Fields are `[Exact Label]`. An Address field's parts are `[Address: City]`, `[Address: Postal Code]`, with the parent's label as the prefix.
- **Date and Date/Time are different types.** `[Date Created]`, `[Date Modified]` and `Now()` are Date/Time; `Today()` is a Date. Every function that takes a Date rejects a Date/Time: write `Year(ToDate([Date Created]))`, and compare `ToDate([Date Created]) < Today()`.
- Move a date with a Duration: `[Due] + Days(3)`, not `[Due] + 3`. Subtracting two dates gives a Duration; `ToDays(...)` turns it into a number.
- The formula must return the type its field is: a Numeric formula returns a number, a Checkbox formula returns a condition (`[Due] < Today()`), a Text formula returns text (wrap numbers in `ToText()`). A form rule condition must be a condition.
- Empty text is not null: test text with `Trim([x]) = ""`, not `IsNull([x])`.
- Count records with `Size(GetRecords(...))`. `Count(GetRecords(...))` is always 1.
- `Round(x, 0.01)` rounds to 2 decimal places. The second argument is a step, so `Round(x, 2)` rounds to the nearest 2.

## Functions that do not exist, and what to write

| Do not write | Write instead |
|---|---|
| `adddays()` | d + Days(n) |
| `addhours()` | t + Hours(n) |
| `addminutes()` | t + Minutes(n) |
| `addmonth()` | AdjustMonth(d, n) |
| `addmonths()` | AdjustMonth(d, n) |
| `addseconds()` | t + Seconds(n) |
| `addweeks()` | d + Weeks(n) |
| `addyear()` | AdjustYear(d, n) |
| `addyears()` | AdjustYear(d, n) |
| `adjustmonths()` | AdjustMonth(d, n) - singular |
| `adjustyears()` | AdjustYear(d, n) - singular |
| `avg()` | Average(...) |
| `char()` | the literal character, or "\n" for a line break |
| `choose()` | Case(i, 1, a, 2, b, 3, c) |
| `chr()` | the literal character, or "\n" for a line break |
| `coalesce()` | Nz(a, b) for Number, Date, Date/Time and Duration; for text If(Trim(a) = "", b, a) |
| `concat()` | a & b |
| `concatenate()` | a & b |
| `countif()` | Size(GetRecords("{fid.EX.'v'}")) |
| `countifs()` | Size(GetRecords("{fid.EX.'v'}")) |
| `currentdate()` | Today() |
| `currentuser()` | User() |
| `dateadd()` | d + Days(n), AdjustMonth(d, m) or AdjustYear(d, y) |
| `datedif()` | ToDays(later - earlier) |
| `datediff()` | ToDays(later - earlier) |
| `datetime()` | ToTimestamp(d, t) |
| `datevalue()` | ToDate(t) |
| `dayname()` | NameOfDay(d) |
| `daysbetween()` | ToDays(b - a) |
| `duration()` | Days(n), Hours(n), Minutes(n) and the like |
| `edate()` | AdjustMonth(d, m) |
| `elseif()` | more condition/result pairs in one If(...) |
| `endswith()` | Ends(t, suffix) |
| `eomonth()` | LastDayOfMonth(d) |
| `format()` | ToFormattedText(n, "comma_dot", 3) |
| `getdate()` | Today() or Now() |
| `getfieldvalue()` | GetFieldValues(records, fid) |
| `has()` | Contains([Multi-select field], "x") |
| `hyperlink()` | a URL formula field, or Rich Text "<a href='" & url & "'>" & label & "</a>" |
| `ifnull()` | Nz(a, b); for text If(Trim(a) = "", b, a) |
| `ifs()` | If(c1, r1, c2, r2, else) - If takes any number of pairs |
| `iif()` | If(c, a, b) |
| `index()` | a relationship and a lookup field, or a formula query |
| `indexof()` | Find(t, s) - 1-based, 0 when absent |
| `instr()` | Find(t, s) - 1-based, 0 when absent |
| `isblank()` | Trim([x]) = "" for text, IsNull([x]) for other types |
| `isempty()` | Trim([x]) = "" for text, IsNull([x]) for other types |
| `isnotnull()` | not IsNull([x]) |
| `isnumber()` | RegexMatch([x], "^-?[0-9]+(\\.[0-9]+)?$") |
| `isoweeknum()` | WeekOfYear(d) |
| `lcase()` | Lower(t) |
| `len()` | Length(t) |
| `lookup()` | a relationship and a lookup field, or a formula query |
| `ltrim()` | Trim(t) |
| `match()` | a relationship and a lookup field, or a formula query |
| `mean()` | Average(...) |
| `monthname()` | NameOfMonth(m) |
| `monthsbetween()` | (Year(b) - Year(a)) * 12 + Month(b) - Month(a) |
| `networkdays()` | WeekdaySub(later, earlier) |
| `number()` | ToNumber(t) |
| `nvl()` | Nz(a, b); for text If(Trim(a) = "", b, a) |
| `parseint()` | ToNumber(t) |
| `pow()` | x ^ y |
| `power()` | x ^ y |
| `proper()` | Upper(Left(t, 1)) & Lower(NotLeft(t, 1)) |
| `quarter()` | Ceil(Month(d) / 3) |
| `repeat()` | no equivalent; PadLeft("", n, t) for one character |
| `replace()` | SearchAndReplace(t, find, replace) |
| `rept()` | no equivalent; PadLeft("", n, t) for one character |
| `rounddown()` | Floor(x, 0.01) - the second argument is a step |
| `roundup()` | Ceil(x, 0.01) - the second argument is a step |
| `rtrim()` | Trim(t) |
| `search()` | Find(t, s) - 1-based, 0 when absent |
| `sign()` | If(x > 0, 1, x < 0, -1, 0) |
| `startswith()` | Begins(t, prefix) |
| `substitute()` | SearchAndReplace(t, find, replace) |
| `substr()` | Mid(t, start, count) - 1-based |
| `substring()` | Mid(t, start, count) - 1-based |
| `sumif()` | SumValues(GetRecords("{fid.EX.'v'}"), fid) |
| `sumifs()` | SumValues(GetRecords("{fid.EX.'v'}"), fid) |
| `switch()` | Case(x, v1, r1, v2, r2, else) |
| `text()` | ToText(x), or ToFormattedText(n, "comma_dot", 3) |
| `textjoin()` | List(",", a, b) - it skips blanks |
| `timevalue()` | ToTimeOfDay(t) |
| `titlecase()` | Upper(Left(t, 1)) & Lower(NotLeft(t, 1)) |
| `tocurrency()` | a Currency formula field that returns the number |
| `todatetime()` | ToTimestamp(ToDate(t)) or ToTimestamp(d, t) |
| `toduration()` | Days(n), Hours(n), Minutes(n) and the like |
| `tointeger()` | Int(ToNumber(t)) |
| `tolower()` | Lower(t) |
| `totime()` | ToTimeOfDay(t) |
| `toupper()` | Upper(t) |
| `trunc()` | Int(x) - truncates toward zero |
| `truncate()` | Int(x) - truncates toward zero |
| `ucase()` | Upper(t) |
| `useremail()` | UserToEmail(User()) |
| `username()` | UserToName(User()) |
| `value()` | ToNumber(t) |
| `vlookup()` | a relationship and a lookup field, or a formula query |
| `weekday()` | DayOfWeek(d) - Sunday is 0 |
| `weeknum()` | WeekOfYear(d) |
| `workday()` | WeekdayAdd(d, n) |
| `xlookup()` | a relationship and a lookup field, or a formula query |

## What a field reads as inside a formula

| Field type | Reads as |
|---|---|
| `Address` | Text |
| `AddressCity` | Text |
| `AddressCountry` | Text |
| `AddressPostalCode` | Text |
| `AddressState` | Text |
| `AddressStreet` | Text |
| `Checkbox` | Boolean |
| `Currency` | Number |
| `Date` | Date |
| `DateCreated` | Date/Time |
| `DateModified` | Date/Time |
| `DateTime` | Date/Time |
| `Duration` | Duration |
| `Email` | Text |
| `FileAttachment` | Text |
| `LastModifiedBy` | User |
| `ListUser` | UserList |
| `MultiselectText` | TextList |
| `Number` | Number |
| `Numeric` | Number |
| `Percent` | Number |
| `PhoneNumber` | Text |
| `Predecessor` | Text |
| `Rating` | Number |
| `RecordID` | Number |
| `RecordOwner` | User |
| `ReportLink` | Text |
| `RichText` | Text |
| `Text` | Text |
| `TextMultiline` | Text |
| `TextMultipleChoice` | Text |
| `TimeOfDay` | TimeOfDay |
| `URL` | Text |
| `User` | User |
| `WorkDate` | WorkDate |

A lookup reads as the type of the field it looks up. A reference field (`Related <Parent>`) reads as the parent's key, which is the Record ID# (a number) unless the parent keys on another field.

## Functions

`x...` means one or more. `|` means either type. Number covers Numeric, Currency, Percent and Rating.

### Logic and nulls

- `If(condition1, result1, [condition2, result2, ...], [else])` -> type of the results
- `Case(value, candidate1, result1, [candidate2, result2, ...], [else])` -> type of the results
- `IsNull(any)` -> Boolean
- `Nz(Number)` -> Number; `Nz(Duration)` -> Duration; `Nz(x, x)` -> same type as the arguments

### Conversion

- `ToText(any)` -> Text
- `ToString(any)` -> Text
- `ToNumber(Text)` -> Number; `ToNumber(Boolean)` -> Number; `ToNumber(Number)` -> Number
- `ToBoolean(Number)` -> Boolean; `ToBoolean(Text)` -> Boolean; `ToBoolean(Boolean)` -> Boolean
- `ToDate(Text)` -> Date; `ToDate(Date/Time)` -> Date; `ToDate(Date)` -> Date; `ToDate(WorkDate)` -> Date
- `ToTimestamp(Date)` -> Date/Time; `ToTimestamp(Date, TimeOfDay)` -> Date/Time; `ToTimestamp(Date/Time)` -> Date/Time
- `ToTimeOfDay(Text)` -> TimeOfDay; `ToTimeOfDay(Date/Time)` -> TimeOfDay; `ToTimeOfDay(TimeOfDay)` -> TimeOfDay
- `ToUnixTime(Date)` -> Number; `ToUnixTime(Date/Time)` -> Number
- `ToWorkDate(Date)` -> WorkDate
- `ToFormattedText(Number, Text)` -> Text; `ToFormattedText(Number, Text, Number)` -> Text; `ToFormattedText(Date, Text)` -> Text; `ToFormattedText(Date/Time, Text)` -> Text; `ToFormattedText(Duration, Text)` -> Text
- `HTMLToText(Text)` -> Text

### Numbers

- `Round(Number)` -> Number; `Round(Number, Number)` -> Number; `Round(Duration, Duration)` -> Duration
- `Ceil(Number)` -> Number; `Ceil(Number, Number)` -> Number; `Ceil(Duration, Duration)` -> Duration
- `Floor(Number)` -> Number; `Floor(Number, Number)` -> Number; `Floor(Duration, Duration)` -> Duration
- `Int(Number)` -> Number
- `Frac(Number)` -> Number
- `Abs(Number)` -> Number; `Abs(Duration)` -> Duration
- `Mod(Number, Number)` -> Number; `Mod(Duration, Duration)` -> Duration
- `Rem(Number, Number)` -> Number; `Rem(Duration, Duration)` -> Duration
- `Sqrt(Number)` -> Number
- `Exp(Number)` -> Number
- `Ln(Number)` -> Number
- `Log(Number)` -> Number
- `PV(Number, Number, Number)` -> Number; `PV(Number, Number, Number, Number)` -> Number

### Aggregating arguments, and records (RecordList, field id)

- `Sum(Number...)` -> Number; `Sum(Duration...)` -> Duration
- `Average(Number...)` -> Number; `Average(Date...)` -> Date; `Average(Date/Time...)` -> Date/Time; `Average(Duration...)` -> Duration; `Average(TimeOfDay...)` -> TimeOfDay; `Average(RecordList, Number)` -> Number
- `Max(any...)` -> same type as the arguments; `Max(RecordList, Number)` -> Number
- `Min(any...)` -> same type as the arguments; `Min(RecordList, Number)` -> Number
- `Median(Number...)` -> Number; `Median(RecordList, Number)` -> Number
- `StDev(Number...)` -> Number; `StDev(RecordList, Number)` -> Number
- `Count(any...)` -> Number

### Text

- `Left(Text, Number)` -> Text; `Left(Text, Text)` -> Text
- `Right(Text, Number)` -> Text; `Right(Text, Text)` -> Text
- `NotLeft(Text, Number)` -> Text; `NotLeft(Text, Text)` -> Text
- `NotRight(Text, Number)` -> Text; `NotRight(Text, Text)` -> Text
- `Mid(Text, Number, Number)` -> Text
- `Part(Text, Number, Text)` -> Text
- `Length(Text)` -> Number
- `Find(Text, Text)` -> Number
- `Contains(Text, Text)` -> Boolean; `Contains(TextList, Text)` -> Boolean; `Contains(UserList, User)` -> Boolean
- `Begins(Text, Text)` -> Boolean
- `Ends(Text, Text)` -> Boolean
- `Upper(Text)` -> Text
- `Lower(Text)` -> Text
- `Trim(Text)` -> Text
- `PadLeft(Text, Number, Text)` -> Text
- `PadRight(Text, Number, Text)` -> Text
- `SearchAndReplace(Text, Text, Text)` -> Text
- `List(Text, Text...)` -> Text
- `RegexMatch(Text, Text)` -> Boolean
- `RegexExtract(Text, Text)` -> Text
- `RegexReplace(Text, Text, Text)` -> Text
- `RemoveNewlineCharacters(Text)` -> Text
- `URLEncode(any)` -> Text
- `URLDecode(Text)` -> Text
- `Base64Encode(Text)` -> Text
- `Base64Decode(Text)` -> Text
- `QB32Encode(Number)` -> Text
- `QB32Decode(Text)` -> Number
- `SHA256(Text)` -> Text

### Lists

- `Split(Text)` -> TextList; `Split(Text, Text)` -> TextList
- `Join(TextList, Text)` -> Text
- `Size(TextList)` -> Number; `Size(RecordList)` -> Number

### Durations

- `Weeks(Number)` -> Duration
- `Days(Number)` -> Duration
- `Hours(Number)` -> Duration
- `Minutes(Number)` -> Duration
- `Seconds(Number)` -> Duration
- `MSeconds(Number)` -> Duration
- `ToWeeks(Duration)` -> Number
- `ToDays(Duration)` -> Number
- `ToHours(Duration)` -> Number
- `ToMinutes(Duration)` -> Number
- `ToSeconds(Duration)` -> Number
- `ToMSeconds(Duration)` -> Number

### Dates

- `Today()` -> Date
- `Now()` -> Date/Time
- `Date(Number, Number, Number)` -> Date
- `Year(Date)` -> Number
- `Month(Date)` -> Number
- `Day(Date)` -> Number
- `DayOfWeek(Date)` -> Number
- `DayOfYear(Date)` -> Number
- `WeekOfYear(Date)` -> Number; `WeekOfYear(Date/Time)` -> Number
- `NameOfDay(Date)` -> Text
- `NameOfMonth(Number)` -> Text; `NameOfMonth(Date)` -> Text; `NameOfMonth(Date/Time)` -> Text
- `AdjustMonth(Date, Number)` -> Date
- `AdjustYear(Date, Number)` -> Date
- `FirstDayOfWeek(Date)` -> Date
- `LastDayOfWeek(Date)` -> Date
- `FirstDayOfMonth(Date)` -> Date
- `LastDayOfMonth(Date)` -> Date
- `FirstDayOfYear(Date)` -> Date
- `LastDayOfYear(Date)` -> Date
- `FirstDayOfPeriod(Date, Duration, Date)` -> Date
- `LastDayOfPeriod(Date, Duration, Date)` -> Date
- `NextDayOfWeek(Date, Number)` -> Date
- `PrevDayOfWeek(Date, Number)` -> Date
- `IsWeekday(Date)` -> Boolean
- `ToWeekdayN(Date)` -> Date
- `ToWeekdayP(Date)` -> Date
- `WeekdayAdd(Date, Number)` -> Date; `WeekdayAdd(WorkDate, Number)` -> WorkDate
- `WeekdaySub(Date, Date)` -> Number
- `WorkdayAdd(WorkDate, Number)` -> WorkDate
- `IsLeapYear(Date)` -> Boolean; `IsLeapYear(Number)` -> Boolean
- `IsLeapDay(Date)` -> Boolean

### Time of day

- `Hour(TimeOfDay)` -> Number
- `Minute(TimeOfDay)` -> Number
- `Second(TimeOfDay)` -> Number
- `MSecond(TimeOfDay)` -> Number

### Users, roles and the application

- `User()` -> User
- `ToUser(Text)` -> User
- `ToUserList(User|UserList...)` -> UserList
- `UserToName(User)` -> Text; `UserToName(User, Text)` -> Text
- `UserToEmail(User)` -> Text
- `UserToID(User)` -> Text
- `UserListToNames(UserList)` -> Text; `UserListToNames(UserList, Text)` -> Text
- `UserListToEmails(UserList)` -> Text
- `UserListToIDs(UserList)` -> Text
- `Includes(UserList, UserList...)` -> Boolean
- `IsUserEmail(Text)` -> Boolean
- `UserRoles(Text)` -> TextList
- `AppID()` -> Text
- `Dbid()` -> Text
- `URLRoot()` -> Text
- `Rurl()` -> Text
- `GetAccessKey()` -> Text
- `GetFieldProperty(Number, Text)` -> any

### Formula queries

- `GetRecords(Text)` -> RecordList; `GetRecords(Text, Text)` -> RecordList
- `GetRecord(Number)` -> RecordList; `GetRecord(Number, Text)` -> RecordList
- `GetRecordByUniqueField(Text, Number)` -> RecordList; `GetRecordByUniqueField(Text, Number, Text)` -> RecordList
- `SumValues(RecordList, Number)` -> Number
- `GetFieldValues(RecordList, Number)` -> TextList
