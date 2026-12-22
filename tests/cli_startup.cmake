# Don't let the current working directory satisfy an accidental DLL dependency.
set(workdir "${CMAKE_CURRENT_BINARY_DIR}/cli-startup-cwd")
file(MAKE_DIRECTORY "${workdir}")
execute_process(COMMAND "${CLI}" WORKING_DIRECTORY "${workdir}"
  RESULT_VARIABLE status ERROR_VARIABLE usage)
if(NOT status STREQUAL "2" OR NOT usage MATCHES "skintokens-cli inspect")
  message(FATAL_ERROR "CLI did not reach its usage handler (status: ${status}): ${usage}")
endif()
