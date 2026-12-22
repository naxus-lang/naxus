// Match the native console's six significant digits and %g exponent rule.
function formatDouble(x) {
  if (Number.isNaN(x)) return "nan";
  const sign = x < 0 || Object.is(x, -0) ? "-" : "";
  if (!Number.isFinite(x)) return sign + "inf";
  if (x === 0) return sign + "0";

  // Keep guard digits so an exact halfway case rounds to an even last digit.
  const [mantissa, exponent] = Math.abs(x).toExponential(100).split("e");
  const digits = mantissa.replace(".", "");
  let n = Number(exponent);
  let scaled = Number(digits.slice(0, 6));
  if (digits[6] > "5" || (digits[6] === "5" &&
      (scaled % 2 || /[1-9]/.test(digits.slice(7))))) scaled++;
  if (scaled === 1000000) {
    scaled = 100000;
    n++;
  }
  if (n >= -4 && n < 6) return sign + Number(scaled + "e" + (n - 5));
  return sign + (scaled / 100000) + "e" + (n < 0 ? "-" : "+") +
    String(Math.abs(n)).padStart(2, "0");
}
