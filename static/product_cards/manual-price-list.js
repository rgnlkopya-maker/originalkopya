(() => {
  const list = document.querySelector(".manual-prices");
  if (!list) return;
  function units(value, scale) {
    const [integer, fraction = ""] = value.replace(",", ".").split(".");
    return BigInt(integer + fraction.padEnd(scale, "0"));
  }
  function convert(raw, rate) {
    if (!/^[0-9]{1,10}(?:[,.][0-9]{0,2})?$/.test(raw) || !/^[0-9]+(?:\.[0-9]{1,6})?$/.test(rate)) return "";
    const denominator = units(rate, 6);
    const numerator = units(raw, 2) * 1000000n;
    const cents = (numerator * 2n + denominator) / (2n * denominator);
    return `${cents / 100n},${String(cents % 100n).padStart(2, "0")}`;
  }
  list.addEventListener("input", ({ target }) => {
    if (!target.matches('input[name="try_amount"]')) return;
    for (const code of ["usd", "eur"]) {
      target.form.elements[`${code}_amount`].value = convert(target.value.trim(), list.dataset[`${code}Rate`]);
    }
  });
})();
