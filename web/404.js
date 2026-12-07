/* 404 page: "wróć" goes back in history when there is history, else home. */
(function () {
  const back = document.getElementById("back");
  if (!back) return;
  back.addEventListener("click", function (event) {
    if (history.length > 1) {
      event.preventDefault();
      history.back();
    }
  });
})();
